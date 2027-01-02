"""Saved web slices follow the Model's mounted library and binding policy."""

import errno
import hashlib
import os
import shutil
import sqlite3
from pathlib import Path
from unittest.mock import Mock

import pytest
from sqlalchemy import event, update
from sqlalchemy.exc import OperationalError
from sqlmodel import col, create_engine, select

from app.core.config import _overlay
from app.core.errors import OperationError
from app.core.time import utcnow
from app.db.models import (
    ExternalLibrary,
    ExternalLibraryCollectionMode,
    ExternalLibraryTombstone,
    File,
    FileRevisionStatus,
    FileType,
    Model,
    SliceStage,
    User,
)
from app.db.session import SQLiteSessionFactory, _set_sqlite_pragmas
from app.modules.administration import runtime_config
from app.modules.ingestion import ingestion, staging_cleanup
from app.modules.library import revisions as library_revisions
from app.modules.library import trash
from app.modules.slicing import revisions, service
from app.modules.sources import external_library, linked_files
from app.modules.sources.external_library import mounted_files, mounted_scan
from app.modules.sources.root_binding import ExternalRootBindingError
from app.modules.storage.storage_backend import local as storage_local
from app.modules.storage.storage_backend.local import LocalStorageBackend
from tests.factories.meshes import box_stl
from tests.factories.slicing import CONFIG, RUNNER, slice_plan


def _mount_method(monkeypatch, method):
    if method == "copy":
        monkeypatch.setattr(
            os, "link", Mock(side_effect=PermissionError(errno.EPERM, "no links"))
        )
    elif method == "mount_link":
        link = os.link

        def cross_device(src, dst, **kwargs):
            if (
                kwargs.get("dst_dir_fd") is not None
                and kwargs.get("src_dir_fd") is None
            ):
                raise OSError(errno.EXDEV, "cross-device link")
            return link(src, dst, **kwargs)

        monkeypatch.setattr(os, "link", cross_device)


@pytest.fixture(params=["link", "copy", "mount_link"])
def publication_method(request, monkeypatch):
    _mount_method(monkeypatch, request.param)


@pytest.fixture
def mounted_preview(
    db_session,
    make_user,
    make_model,
    make_file,
    make_external_library,
    make_collection,
    work_engine,
    tmp_path,
):
    _overlay.update(slicing_runner=str(RUNNER), slicing_config=str(CONFIG))
    runtime_config.set_external_libraries_enabled(db_session, True)
    root = tmp_path / "mount"
    root.mkdir()
    library = make_external_library(
        root,
        writeback_enabled=True,
        collection_mode=ExternalLibraryCollectionMode.MIRROR,
    )
    collection = make_collection("Clamps", parent=make_collection("Parts"))
    model = make_model(collection=collection)
    mesh = root / "Parts" / "Clamps" / "clip.stl"
    mesh.parent.mkdir(parents=True)
    data = box_stl(10, 12, 14)
    mesh.write_bytes(data)
    source = make_file(
        model,
        filename=mesh.name,
        path=str(mesh),
        external=True,
        external_library_id=library.id,
        size_bytes=len(data),
        sha256=hashlib.sha256(data).hexdigest(),
    )
    actor = make_user(superuser=True)
    plan = slice_plan(model.id, source.design_version_id, source.id, source.sha256)
    queued = service.create(db_session, actor, plan, "nas")
    work_engine.drain()
    preview = service.get(db_session, actor, queued.id)
    assert preview.stage == SliceStage.COMPLETED
    return actor, preview, library, root


def _external_toolpaths(session):
    return session.exec(
        select(File).where(
            File.file_type == FileType.GCODE, col(File.is_external).is_(True)
        )
    ).all()


def _rescan(library_id):
    summary = external_library.scan_library(library_id)
    assert not summary["aborted"]
    assert not summary["errors"]
    assert summary["added"] == 0


def _interrupt_move(monkeypatch, library_id, interrupt):
    compare = mounted_scan.compare_with_catalog

    def compare_then_interrupt(*args, **kwargs):
        changes = compare(*args, **kwargs)
        assert len(changes.moves.files) == 1
        interrupt()
        return changes

    with monkeypatch.context() as patch:
        patch.setattr(mounted_scan, "compare_with_catalog", compare_then_interrupt)
        summary = external_library.scan_library(library_id)

    assert not summary["aborted"]
    assert not summary["errors"]
    assert summary["moved"] == summary["added"] == 0


def _rescan_after_failure(session, library, actor, preview):
    library_id = library.id
    session.commit()
    _rescan(library_id)
    session.expire_all()
    assert not _external_toolpaths(session)
    chunks, _ = service.open_download(session, actor, preview.id)
    assert hashlib.sha256(b"".join(chunks)).hexdigest() == preview.result.sha256


def _remount(root, detached):
    if detached.exists():
        assert not list(root.iterdir())
        root.rmdir()
        detached.rename(root)


def _save_then_remove(session, actor, preview):
    saved = revisions.save(session, actor, preview.id)
    assert saved.revision_file_id is not None
    library_revisions.remove_revision(
        session, actor, saved.model_id, saved.revision_file_id
    )
    return saved


def _guard(session, file):
    return session.exec(
        select(ExternalLibraryTombstone).where(
            ExternalLibraryTombstone.library_id == file.external_library_id,
            ExternalLibraryTombstone.source_key == file.source_key,
        )
    ).one()


def _assert_only_removed_experiment(session, saved):
    session.expire_all()
    (row,) = _external_toolpaths(session)
    assert row.id == saved.revision_file_id
    assert row.deleted_at is not None
    assert not row.is_recommended
    return row


def _remove_then_return(root, library_id):
    (path,) = root.rglob("*.gcode")
    away = path.rename(root.parent / "away.gcode")
    assert external_library.scan_library(library_id)["removed"] == 1
    away.rename(path)
    return path


def _move_to_root(session, revision, path):
    linked_files.move_linked_file(
        session,
        revision,
        path=str(path),
        source_key=path.name,
        source_mtime=path.stat().st_mtime,
    )


@pytest.fixture
def equal_trials(db_session, mounted_preview, make_model, make_file, work_engine):
    actor, preview, library, root = mounted_preview
    saved = revisions.save(db_session, actor, preview.id)
    first = db_session.get_one(File, saved.revision_file_id)
    old = Path(first.path).rename(root / "reserved.gcode")
    assert external_library.scan_library(library.id)["moved"] == 1
    old.rename(root / "current.gcode")
    assert external_library.scan_library(library.id)["moved"] == 1
    db_session.refresh(first)
    mesh = root / "second.stl"
    data = box_stl(5, 6, 7)
    mesh.write_bytes(data)
    source = make_file(
        make_model(),
        filename=mesh.name,
        path=str(mesh),
        external=True,
        external_library_id=library.id,
        size_bytes=len(data),
        sha256=hashlib.sha256(data).hexdigest(),
    )
    plan = slice_plan(
        source.model_id, source.design_version_id, source.id, source.sha256
    )
    queued = service.create(db_session, actor, plan, "second")
    work_engine.drain()
    other = revisions.save(db_session, actor, queued.id)
    second = db_session.get_one(File, other.revision_file_id)
    assert first.sha256 == second.sha256
    assert first.ingestion_key != second.ingestion_key
    return library.id, first, second, old


class TestSave:
    @pytest.mark.usefixtures("publication_method")
    def test_places_the_revision_in_the_mirrored_collection(
        self, db_session, mounted_preview
    ):
        actor, preview, library, root = mounted_preview

        saved = revisions.save(db_session, actor, preview.id)

        assert saved.stage == SliceStage.SAVED
        revision = db_session.get_one(File, saved.revision_file_id)
        assert revision.is_external
        assert revision.external_library_id == library.id
        assert revision.manual_promotion_only
        assert not revision.is_recommended
        assert revision.design_version_id == preview.design_version_id
        path = root / "Parts" / "Clamps" / revision.original_filename
        assert Path(revision.path) == path
        assert hashlib.sha256(path.read_bytes()).hexdigest() == preview.result.sha256
        _rescan(library.id)
        db_session.refresh(revision)
        assert revision.deleted_at is None
        assert not revision.is_recommended

    def test_keeps_the_revision_in_the_vault_for_a_read_only_source(
        self, db_session, mounted_preview
    ):
        actor, preview, library, root = mounted_preview
        library.writeback_enabled = False
        db_session.commit()

        saved = revisions.save(db_session, actor, preview.id)

        revision = db_session.get_one(File, saved.revision_file_id)
        assert not revision.is_external
        assert revision.external_library_id is None
        assert Path(revision.path).is_file()
        assert not list(root.rglob("*.gcode"))

    def test_refuses_a_replaced_mount_without_losing_the_preview(
        self, db_session, mounted_preview
    ):
        actor, preview, _, root = mounted_preview
        root.rename(root.with_name("detached"))
        root.mkdir()

        with pytest.raises(ExternalRootBindingError):
            revisions.save(db_session, actor, preview.id)

        assert not list(root.iterdir())
        assert not db_session.exec(
            select(File).where(
                File.model_id == preview.model_id, File.file_type == FileType.GCODE
            )
        ).all()
        chunks, _ = service.open_download(db_session, actor, preview.id)
        assert hashlib.sha256(b"".join(chunks)).hexdigest() == preview.result.sha256

    def test_refuses_revoked_writeback_before_publication(
        self, db_session, mounted_preview, monkeypatch
    ):
        actor, preview, _, root = mounted_preview
        resolve = ingestion.resolve_write_target

        def revoke(session, **kwargs):
            target = resolve(session, **kwargs)
            session.execute(
                update(User).where(col(User.id) == actor.id).values(is_active=False)
            )
            return target

        def unexpected_write(*args, **kwargs):
            pytest.fail("revoked operator published bytes")

        monkeypatch.setattr(ingestion, "resolve_write_target", revoke)
        monkeypatch.setattr(LocalStorageBackend, "move_in", unexpected_write)

        with pytest.raises(OperationError, match="slicing_stale"):
            revisions.save(db_session, actor, preview.id)

        assert not list(root.rglob("*.gcode"))
        assert not _external_toolpaths(db_session)

    def test_refuses_an_existing_source_tombstone(self, db_session, mounted_preview):
        actor, preview, library, root = mounted_preview
        removed = ExternalLibraryTombstone(
            library_id=library.id,
            source_key=f"Parts/Clamps/clip-{preview.id[:10]}.gcode",
            sha256="d" * 64,
            reason="revision_trashed",
        )
        db_session.add(removed)
        db_session.commit()

        with pytest.raises(OperationError, match="slicing_stale"):
            revisions.save(db_session, actor, preview.id)

        db_session.refresh(removed)
        assert removed.reason == "revision_trashed"
        assert removed.cleared_at is None
        assert not list(root.rglob("*.gcode"))

    @pytest.mark.usefixtures("publication_method")
    @pytest.mark.parametrize("failure", ["revoked", "retargeted", "commit"])
    def test_rolls_back_a_refused_external_revision(
        self, db_session, mounted_preview, failure
    ):
        actor, preview, library, root = mounted_preview
        owner_id = actor.id
        other = shutil.copytree(root, root.with_name("copy"))

        def revoke(session, context):
            if any(isinstance(row, File) for row in session.new):
                session.execute(
                    update(User).where(col(User.id) == owner_id).values(is_active=False)
                )

        def refuse(session):
            if _external_toolpaths(session):
                raise RuntimeError("refused")

        def retarget(session, context):
            if any(isinstance(row, File) for row in session.new):
                session.execute(
                    update(ExternalLibrary)
                    .where(col(ExternalLibrary.id) == library.id)
                    .values(root_path=str(other))
                )

        hook, callback, error, match = {
            "revoked": ("after_flush", revoke, OperationError, "slicing_stale"),
            "retargeted": (
                "after_flush",
                retarget,
                ExternalRootBindingError,
                "path_outside_library_root",
            ),
            "commit": ("before_commit", refuse, RuntimeError, "refused"),
        }[failure]
        event.listen(db_session, hook, callback)

        with pytest.raises(error, match=match):
            revisions.save(db_session, actor, preview.id)

        event.remove(db_session, hook, callback)
        assert not list(root.rglob("*.gcode"))
        assert not list(other.rglob("*.gcode"))
        _rescan_after_failure(db_session, library, actor, preview)
        retry = revisions.save(db_session, actor, preview.id)
        assert retry.result == preview.result
        assert retry.stage == SliceStage.SAVED

    @pytest.mark.parametrize("failure", ["lost_receipt", "mount_replaced"])
    def test_preserves_unconfirmed_bytes_without_automatic_ingestion(
        self, db_session, mounted_preview, monkeypatch, failure
    ):
        actor, preview, library, root = mounted_preview
        move_in = LocalStorageBackend.move_in
        detached = root.with_name("detached")

        def interrupted(*args, **kwargs):
            receipt = move_in(*args, **kwargs)
            if failure == "lost_receipt":
                raise ExternalRootBindingError("lost_receipt")
            root.rename(detached)
            root.mkdir()
            return receipt

        monkeypatch.setattr(LocalStorageBackend, "move_in", interrupted)

        with pytest.raises(ExternalRootBindingError):
            revisions.save(db_session, actor, preview.id)

        _remount(root, detached)
        (path,) = root.rglob("*.gcode")
        assert hashlib.sha256(path.read_bytes()).hexdigest() == preview.result.sha256
        _rescan_after_failure(db_session, library, actor, preview)

    def test_preserves_a_replaced_file_during_rollback(
        self, db_session, mounted_preview
    ):
        actor, preview, _, root = mounted_preview

        def replace(session):
            if _external_toolpaths(session):
                (path,) = root.rglob("*.gcode")
                path.unlink()
                path.write_bytes(b"belongs to someone else")
                raise RuntimeError("refused")

        event.listen(db_session, "before_commit", replace)

        with pytest.raises(RuntimeError, match="refused"):
            revisions.save(db_session, actor, preview.id)

        event.remove(db_session, "before_commit", replace)
        (path,) = root.rglob("*.gcode")
        assert path.read_bytes() == b"belongs to someone else"
        assert not _external_toolpaths(db_session)

    @pytest.mark.usefixtures("publication_method")
    @pytest.mark.parametrize("change", ["missing", "replacement", "identical_copy"])
    def test_refuses_a_lost_publication_before_adoption(
        self, db_session, mounted_preview, change
    ):
        actor, preview, library, root = mounted_preview
        published = []

        def displace(session, context):
            for row in session.new:
                if not isinstance(row, File):
                    continue
                path = Path(row.path)
                published.append(path)
                if change == "missing":
                    path.unlink()
                else:
                    replacement = root.parent / "other.gcode"
                    replacement.write_bytes(
                        path.read_bytes()
                        if change == "identical_copy"
                        else b"other toolpath"
                    )
                    replacement.replace(path)

        event.listen(db_session, "after_flush", displace)
        try:
            with pytest.raises(OperationError, match="slicing_stale"):
                revisions.save(db_session, actor, preview.id)
        finally:
            event.remove(db_session, "after_flush", displace)

        (path,) = published
        assert service.get(db_session, actor, preview.id).stage == SliceStage.COMPLETED
        staging_cleanup.prune_expired(db_session)
        _rescan_after_failure(db_session, library, actor, preview)

        saved = revisions.save(db_session, actor, preview.id)
        assert saved.stage == SliceStage.SAVED
        (row,) = _external_toolpaths(db_session)
        assert row.id == saved.revision_file_id
        assert row.manual_promotion_only and not row.is_recommended
        if change != "missing":
            assert Path(row.path) != path
            if change == "identical_copy":
                assert path.read_bytes() == Path(row.path).read_bytes()
            else:
                assert path.read_bytes() == b"other toolpath"
        chunks, _ = service.open_download(db_session, actor, preview.id)
        assert hashlib.sha256(b"".join(chunks)).hexdigest() == preview.result.sha256

    @pytest.mark.parametrize("method", ["link", "copy", "mount_link"])
    @pytest.mark.parametrize("replace", [False, True])
    def test_rejects_lost_ownership_before_the_receipt_returns(
        self, db_session, mounted_preview, monkeypatch, method, replace
    ):
        actor, preview, library, root = mounted_preview
        publish = storage_local.publish_staged_file
        original = root.parent / "original.gcode"
        replacements = []

        def swap(staged, destination, **kwargs):
            method = publish(staged, destination, **kwargs)
            if destination.suffix == ".gcode" and not original.exists():
                (path,) = root.rglob("*.gcode")
                path.rename(original)
                if replace:
                    path.write_bytes(original.read_bytes())
                    replacements.append(path.stat())
            return method

        _mount_method(monkeypatch, method)
        monkeypatch.setattr(storage_local, "publish_staged_file", swap)

        with pytest.raises(OperationError, match="slicing_stale"):
            revisions.save(db_session, actor, preview.id)

        assert original.is_file()
        if replace:
            (replacement,) = root.rglob("*.gcode")
            (other,) = replacements
            assert os.path.samestat(replacement.stat(), other)
            assert replacement.read_bytes() == original.read_bytes()
            assert replacement.stat().st_ino != original.stat().st_ino
        else:
            assert not list(root.rglob("*.gcode"))
        _rescan_after_failure(db_session, library, actor, preview)

    def test_a_lost_commit_confirmation_preserves_the_saved_revision(
        self, db_session, mounted_preview, monkeypatch
    ):
        actor, preview, _, root = mounted_preview
        commit = db_session.commit

        def lose_ack():
            adopted = bool(_external_toolpaths(db_session))
            commit()
            if adopted:
                raise ConnectionError("lost acknowledgement")

        monkeypatch.setattr(db_session, "commit", lose_ack)

        with pytest.raises(ConnectionError, match="lost acknowledgement"):
            revisions.save(db_session, actor, preview.id)

        saved = revisions.save(db_session, actor, preview.id)
        (row,) = _external_toolpaths(db_session)
        assert saved.revision_file_id == row.id
        assert row.manual_promotion_only
        assert not row.is_recommended
        (path,) = root.rglob("*.gcode")
        assert hashlib.sha256(path.read_bytes()).hexdigest() == preview.result.sha256

    @pytest.mark.parametrize("state", ["live", "trashed", "pending"])
    @pytest.mark.parametrize("filename", ["export.gcode", "export.gcode.3mf"])
    def test_discovery_of_matching_trial_bytes_requires_review(
        self, db_session, mounted_preview, state, filename
    ):
        actor, preview, library, root = mounted_preview
        copy = root / filename
        trial = None
        if state == "pending":
            chunks, _ = service.open_download(db_session, actor, preview.id)
            copy.write_bytes(b"".join(chunks))
            db_session.add(
                ExternalLibraryTombstone(
                    library_id=library.id,
                    source_key="pending.gcode",
                    reason="pending_writeback",
                    sha256=preview.result.sha256,
                )
            )
            db_session.commit()
        else:
            saved = revisions.save(db_session, actor, preview.id)
            assert saved.revision_file_id is not None
            trial = db_session.get_one(File, saved.revision_file_id)
            if state == "trashed":
                library_revisions.remove_revision(
                    db_session, actor, saved.model_id, saved.revision_file_id
                )
                Path(trial.path).rename(copy)
            else:
                shutil.copyfile(trial.path, copy)

        summary = external_library.scan_library(library.id)

        assert summary["added"] == 1
        db_session.expire_all()
        found = db_session.exec(select(File).where(File.path == str(copy))).one()
        assert found.file_type == FileType.GCODE
        assert not found.is_recommended
        assert found.manual_promotion_only
        assert found.revision_status == FileRevisionStatus.NEEDS_TEST
        assert found.sha256 == preview.result.sha256
        assert found.ingestion_key != f"slice:{preview.id}"
        if trial is not None:
            assert found.id != trial.id
            assert (trial.deleted_at is not None) == (state == "trashed")
        _rescan(library.id)

    @pytest.mark.parametrize("other_library", [False, True])
    def test_discovery_outside_the_trial_scope_keeps_ordinary_recommendation(
        self,
        db_session,
        mounted_preview,
        make_external_library,
        other_library,
        tmp_path,
    ):
        actor, preview, library, root = mounted_preview
        saved = revisions.save(db_session, actor, preview.id)
        trial = db_session.get_one(File, saved.revision_file_id)
        contents = Path(trial.path).read_bytes()
        if other_library:
            root = tmp_path / "separate"
            root.mkdir()
            library = make_external_library(root)
        else:
            contents += b"\n; independent print\n"
        source = root / "ordinary.gcode"
        source.write_bytes(contents)
        db_session.commit()

        assert external_library.scan_library(library.id)["added"] == 1

        db_session.expire_all()
        found = db_session.exec(select(File).where(File.path == str(source))).one()
        assert found.is_recommended
        assert not found.manual_promotion_only

    def test_discovery_rechecks_a_trial_saved_during_comparison(
        self, db_session, mounted_preview, monkeypatch
    ):
        actor, preview, library, root = mounted_preview
        copy = root / "export.gcode"
        chunks, _ = service.open_download(db_session, actor, preview.id)
        copy.write_bytes(b"".join(chunks))
        db_session.commit()
        compare = mounted_scan.compare_with_catalog

        def save_after_comparison(*args, **kwargs):
            changes = compare(*args, **kwargs)
            revisions.save(db_session, actor, preview.id)
            return changes

        monkeypatch.setattr(mounted_scan, "compare_with_catalog", save_after_comparison)
        summary = external_library.scan_library(library.id)
        assert not summary["errors"] and summary["added"] == 1
        db_session.expire_all()
        found = db_session.exec(select(File).where(File.path == str(copy))).one()
        assert not found.is_recommended
        assert found.manual_promotion_only
        assert found.revision_status == FileRevisionStatus.NEEDS_TEST

    def test_a_discovered_copy_keeps_its_own_reservations(
        self, db_session, mounted_preview
    ):
        actor, preview, library, root = mounted_preview
        saved = revisions.save(db_session, actor, preview.id)
        trial = db_session.get_one(File, saved.revision_file_id)
        original = Path(trial.path)
        first, middle, last = (root / f"{n}.gcode" for n in range(3))
        shutil.copyfile(original, first)
        assert external_library.scan_library(library.id)["added"] == 1
        copy = db_session.exec(select(File).where(File.path == str(first))).one()
        for path in (middle, last, middle, first):
            Path(copy.path).rename(path)
            summary = external_library.scan_library(library.id)
            assert not summary["errors"] and summary["moved"] == 1
            db_session.refresh(copy)
            assert Path(copy.path) == path and copy.deleted_at is None
            assert copy.manual_promotion_only and not copy.is_recommended
            assert _guard(db_session, copy).reason == "manual_revision"
        db_session.refresh(trial)
        assert copy.ingestion_key and copy.ingestion_key != trial.ingestion_key
        assert Path(trial.path) == original and trial.deleted_at is None

    @pytest.mark.parametrize("legacy", [False, True])
    def test_refresh_of_ordinary_gcode_recognizes_trial_bytes(
        self, db_session, mounted_preview, legacy
    ):
        actor, preview, library, root = mounted_preview
        saved = revisions.save(db_session, actor, preview.id)
        trial = db_session.get_one(File, saved.revision_file_id)
        path = root / "previous.gcode"
        path.write_bytes(b"G1 X1\n")
        assert external_library.scan_library(library.id)["added"] == 1
        copy = db_session.exec(select(File).where(File.path == str(path))).one()
        assert copy.is_recommended
        if legacy:
            copy.source_key = None
            db_session.commit()
        shutil.copyfile(trial.path, path)
        assert external_library.scan_library(library.id)["updated"] == 1
        db_session.refresh(copy)
        assert copy.sha256 == trial.sha256 and copy.source_key == path.name
        assert copy.manual_promotion_only and not copy.is_recommended
        assert copy.revision_status == FileRevisionStatus.NEEDS_TEST
        assert copy.ingestion_key and copy.ingestion_key != trial.ingestion_key
        assert _guard(db_session, copy).reason == "manual_revision"

    def test_removal_keeps_external_experiments_out_of_discovery(
        self, db_session, mounted_preview
    ):
        actor, preview, library, root = mounted_preview
        saved = _save_then_remove(db_session, actor, preview)

        _rescan(library.id)

        _assert_only_removed_experiment(db_session, saved)
        (path,) = root.rglob("*.gcode")
        assert hashlib.sha256(path.read_bytes()).hexdigest() == preview.result.sha256

    def test_restoring_the_model_leaves_separately_deleted_experiments_in_trash(
        self, db_session, mounted_preview
    ):
        actor, preview, library, root = mounted_preview
        saved = _save_then_remove(db_session, actor, preview)
        model = db_session.get_one(Model, saved.model_id)
        trash.soft_delete_model(db_session, model)

        trash.restore_resource(db_session, model)
        _rescan(library.id)

        row = _assert_only_removed_experiment(db_session, saved)
        source = db_session.get_one(File, saved.source_file_id)
        assert source.deleted_at is None
        assert _guard(db_session, source).cleared_at is not None
        guard = _guard(db_session, row)
        assert guard.reason == "revision_trashed"
        assert guard.cleared_at is None
        assert Path(row.path).is_relative_to(root)
        assert (
            hashlib.sha256(Path(row.path).read_bytes()).hexdigest()
            == preview.result.sha256
        )

    def test_bulk_model_restore_preserves_discovery_protection_for_a_live_experiment(
        self, db_session, mounted_preview
    ):
        actor, preview, library, root = mounted_preview
        saved = revisions.save(db_session, actor, preview.id)
        model = db_session.get_one(Model, saved.model_id)
        trash.soft_delete_models(db_session, [model])
        db_session.commit()

        refused = trash.restore_models(db_session, [model])
        db_session.commit()
        _remove_then_return(root, library.id)
        _rescan(library.id)

        assert not refused
        _assert_only_removed_experiment(db_session, saved)

    def test_restoring_a_revision_preserves_discovery_protection_for_the_experiment(
        self, db_session, mounted_preview
    ):
        actor, preview, library, root = mounted_preview
        saved = _save_then_remove(db_session, actor, preview)
        revision = db_session.get_one(File, saved.revision_file_id)

        trash.restore_resource(db_session, revision)

        assert revision.deleted_at is None
        assert not revision.is_recommended
        guard = _guard(db_session, revision)
        assert guard.reason == "manual_revision"
        assert guard.cleared_at is None
        _remove_then_return(root, library.id)
        _rescan(library.id)
        _assert_only_removed_experiment(db_session, saved)

    def test_a_returning_experiment_cannot_become_a_first_recommendation(
        self, db_session, mounted_preview
    ):
        actor, preview, library, root = mounted_preview
        saved = revisions.save(db_session, actor, preview.id)
        path = _remove_then_return(root, library.id)

        _rescan(library.id)

        _assert_only_removed_experiment(db_session, saved)
        assert hashlib.sha256(path.read_bytes()).hexdigest() == preview.result.sha256

    @pytest.mark.parametrize("cleared", [False, True])
    def test_a_moved_experiment_stays_out_of_discovery(
        self, db_session, mounted_preview, cleared
    ):
        actor, preview, library, root = mounted_preview
        saved = revisions.save(db_session, actor, preview.id)
        revision = db_session.get_one(File, saved.revision_file_id)
        original = Path(revision.path)
        moved = original.with_name("renamed.gcode")
        key = moved.relative_to(root).as_posix()
        if cleared:
            db_session.add(
                ExternalLibraryTombstone(
                    library_id=library.id,
                    source_key=key,
                    reason="model_trashed",
                    cleared_at=utcnow(),
                )
            )
        db_session.commit()
        original.rename(moved)

        assert external_library.scan_library(library.id)["moved"] == 1
        db_session.refresh(revision)
        assert revision.source_key == key
        assert revision.manual_promotion_only and not revision.is_recommended
        assert _remove_then_return(root, library.id) == moved
        _rescan(library.id)

        row = _assert_only_removed_experiment(db_session, saved)
        guard = _guard(db_session, row)
        assert guard.reason == "manual_revision"
        assert guard.sha256 == preview.result.sha256
        assert guard.cleared_at is None
        shutil.copyfile(moved, original)
        _rescan(library.id)
        _assert_only_removed_experiment(db_session, saved)

    def test_move_rollback_keeps_the_original_reservation(
        self, db_session, mounted_preview
    ):
        actor, preview, _, root = mounted_preview
        saved = revisions.save(db_session, actor, preview.id)
        revision = db_session.get_one(File, saved.revision_file_id)
        original = revision.source_key
        moved = Path(revision.path).rename(root / "moved.gcode")

        def refuse(session):
            session.flush()
            assert _guard(session, revision).reason == "manual_revision"
            raise RuntimeError("move refused")

        event.listen(db_session, "before_commit", refuse)
        try:
            with pytest.raises(RuntimeError, match="move refused"):
                _move_to_root(db_session, revision, moved)
        finally:
            event.remove(db_session, "before_commit", refuse)
            db_session.rollback()

        assert revision.source_key == original
        guard = db_session.exec(select(ExternalLibraryTombstone)).one()
        assert guard.source_key == original
        assert guard.cleared_at is None
        assert hashlib.sha256(moved.read_bytes()).hexdigest() == preview.result.sha256

    def test_an_ordinary_move_keeps_discovery_enabled(
        self, db_session, mounted_preview
    ):
        _, preview, library, root = mounted_preview
        design = db_session.get_one(File, preview.source_file_id)
        moved = Path(design.path).rename(root / "renamed.stl")

        assert external_library.scan_library(library.id)["moved"] == 1

        db_session.refresh(design)
        assert design.source_key == moved.name
        assert not db_session.exec(select(ExternalLibraryTombstone)).all()

    def test_follows_a_trial_back_to_its_previous_names(
        self, db_session, mounted_preview
    ):
        actor, preview, library, root = mounted_preview
        saved = revisions.save(db_session, actor, preview.id)
        trial = db_session.get_one(File, saved.revision_file_id)
        original = Path(trial.path)
        middle = root / "middle.gcode"
        last = root / "last.gcode"

        for path in (middle, last, middle, original):
            Path(trial.path).rename(path)
            summary = external_library.scan_library(library.id)
            assert summary["moved"] == 1
            assert summary["removed"] == summary["added"] == 0
            db_session.refresh(trial)
            assert Path(trial.path) == path
            assert trial.deleted_at is None
            assert trial.manual_promotion_only and not trial.is_recommended
            assert _guard(db_session, trial).reason == "manual_revision"

        shutil.copyfile(original, middle)
        shutil.copyfile(original, last)
        _rescan(library.id)
        (row,) = _external_toolpaths(db_session)
        assert row.id == saved.revision_file_id
        chunks, _ = service.open_download(db_session, actor, saved.id)
        assert hashlib.sha256(b"".join(chunks)).hexdigest() == preview.result.sha256

    def test_a_reserved_name_without_a_digest_stays_private(
        self, db_session, mounted_preview
    ):
        actor, preview, library, root = mounted_preview
        saved = revisions.save(db_session, actor, preview.id)
        trial = db_session.get_one(File, saved.revision_file_id)
        guard = _guard(db_session, trial)
        original = Path(trial.path)
        moved = original.rename(root / "moved.gcode")
        assert external_library.scan_library(library.id)["moved"] == 1
        db_session.refresh(guard)
        guard.sha256 = None
        db_session.commit()
        moved.rename(original)

        summary = external_library.scan_library(library.id)

        assert summary["moved"] == summary["added"] == 0
        assert summary["removed"] == 1
        _rescan(library.id)
        removed = _assert_only_removed_experiment(db_session, saved)
        assert Path(removed.path) == moved
        assert guard.cleared_at is None
        assert original.is_file()

    @pytest.mark.parametrize("changed", [False, True])
    def test_does_not_match_an_unrelated_return(
        self, db_session, mounted_preview, changed
    ):
        actor, preview, library, root = mounted_preview
        saved = revisions.save(db_session, actor, preview.id)
        trial = db_session.get_one(File, saved.revision_file_id)
        reserved = Path(trial.path)
        live = reserved.rename(root / "current.gcode")
        assert external_library.scan_library(library.id)["moved"] == 1
        data = live.read_bytes()
        if changed:
            live.unlink()
            data = bytes([data[0] ^ 1]) + data[1:]
        reserved.write_bytes(data)

        summary = external_library.scan_library(library.id)

        assert summary["moved"] == summary["added"] == 0
        assert summary["removed"] == int(changed)
        db_session.refresh(trial)
        assert Path(trial.path) == live
        assert (trial.deleted_at is not None) == changed
        assert not trial.is_recommended
        _rescan(library.id)
        assert reserved.read_bytes() == data

    @pytest.mark.parametrize("destination", ["new", "cleared", "touched"])
    def test_removal_during_a_move_cannot_publish_the_trial(
        self, db_session, mounted_preview, monkeypatch, destination
    ):
        actor, preview, library, root = mounted_preview
        saved = revisions.save(db_session, actor, preview.id)
        trial = db_session.get_one(File, saved.revision_file_id)
        original = Path(trial.path)
        moved = original.rename(root / "new.gcode")
        if destination == "cleared":
            db_session.add(
                ExternalLibraryTombstone(
                    library_id=library.id,
                    source_key=moved.name,
                    reason="model_trashed",
                    cleared_at=utcnow(),
                )
            )
            db_session.commit()

        def remove():
            if destination == "touched":
                stamp = moved.stat()
                os.utime(moved, ns=(stamp.st_atime_ns, stamp.st_mtime_ns + 10**10))
            library_revisions.remove_revision(
                db_session, actor, saved.model_id, trial.id
            )

        _interrupt_move(monkeypatch, library.id, remove)
        summary = external_library.scan_library(library.id)

        assert not [
            row.id for row in _external_toolpaths(db_session) if row.is_recommended
        ]
        assert summary["added"] == summary["moved"] == 0
        assert not summary["errors"] and not summary["aborted"]
        row = _assert_only_removed_experiment(db_session, saved)
        assert Path(row.path) == original
        assert _guard(db_session, row).reason == "revision_trashed"
        trash.restore_resource(db_session, row)
        assert external_library.scan_library(library.id)["moved"] == 1
        db_session.refresh(row)
        assert Path(row.path) == moved
        assert row.deleted_at is None and not row.is_recommended
        assert _guard(db_session, row).reason == "manual_revision"

    def test_removal_during_a_return_keeps_the_last_known_location(
        self, db_session, mounted_preview, monkeypatch
    ):
        actor, preview, library, root = mounted_preview
        saved = revisions.save(db_session, actor, preview.id)
        trial = db_session.get_one(File, saved.revision_file_id)
        reserved = Path(trial.path)
        last = reserved.rename(root / "last.gcode")
        assert external_library.scan_library(library.id)["moved"] == 1
        db_session.refresh(trial)
        last.rename(reserved)

        def remove():
            library_revisions.remove_revision(
                db_session, actor, saved.model_id, trial.id
            )

        _interrupt_move(monkeypatch, library.id, remove)
        row = _assert_only_removed_experiment(db_session, saved)
        assert Path(row.path) == last
        assert _guard(db_session, row).reason == "revision_trashed"
        _rescan(library.id)

    @pytest.mark.parametrize("removed", [True, False])
    @pytest.mark.parametrize(
        "reason", ["pending_writeback", "revision_trashed", "manual_revision"]
    )
    def test_a_concurrent_reservation_survives_an_interrupted_move(
        self, db_session, mounted_preview, monkeypatch, reason, removed
    ):
        actor, preview, library, root = mounted_preview
        saved = revisions.save(db_session, actor, preview.id)
        trial = db_session.get_one(File, saved.revision_file_id)
        moved = Path(trial.path).rename(root / "reserved.gcode")
        other = ExternalLibraryTombstone(
            library_id=library.id, source_key=moved.name, reason=reason, sha256="d" * 64
        )

        def claim_then_remove():
            db_session.add(other)
            db_session.commit()
            if removed:
                library_revisions.remove_revision(
                    db_session, actor, saved.model_id, trial.id
                )

        _interrupt_move(monkeypatch, library.id, claim_then_remove)
        if removed:
            _rescan(library.id)
            _assert_only_removed_experiment(db_session, saved)
        else:
            db_session.refresh(trial)
            assert trial.deleted_at is None
            assert Path(trial.path) != moved
            assert _guard(db_session, trial).reason == "manual_revision"
        assert other.reason == reason
        assert other.sha256 == "d" * 64
        assert other.cleared_at is None

    @pytest.mark.parametrize("touched", [True, False])
    def test_a_moved_trial_rechecks_only_changed_content_stamps(
        self, db_session, mounted_preview, monkeypatch, touched
    ):
        actor, preview, library, root = mounted_preview
        saved = revisions.save(db_session, actor, preview.id)
        trial = db_session.get_one(File, saved.revision_file_id)
        moved = Path(trial.path).rename(root / "live.gcode")
        compare = mounted_scan.compare_with_catalog
        digest = Mock(wraps=mounted_files.sha256_stream)

        def compare_then_touch(*args, **kwargs):
            changes = compare(*args, **kwargs)
            if touched:
                stamp = moved.stat()
                os.utime(moved, ns=(stamp.st_atime_ns, stamp.st_mtime_ns + 10**10))
            return changes

        monkeypatch.setattr(mounted_scan, "compare_with_catalog", compare_then_touch)
        monkeypatch.setattr(mounted_files, "sha256_stream", digest)
        assert external_library.scan_library(library.id)["moved"] == 1

        db_session.refresh(trial)
        assert Path(trial.path) == moved
        assert trial.source_mtime == moved.stat().st_mtime
        assert digest.call_count == (2 if touched else 1)

    @pytest.mark.parametrize("change", ["directory", "growth"])
    def test_a_move_abandons_a_file_changed_during_reverification(
        self, db_session, mounted_preview, monkeypatch, change
    ):
        actor, preview, library, root = mounted_preview
        saved = revisions.save(db_session, actor, preview.id)
        trial = db_session.get_one(File, saved.revision_file_id)
        folder = root / "destination"
        folder.mkdir()
        moved = Path(trial.path).rename(folder / "claimed.gcode")
        key = moved.relative_to(root).as_posix()
        digest = mounted_files.sha256_stream
        bytes_read = []

        def mutate_during_read(stream, **kwargs):
            if change == "directory":
                folder.rename(root.parent / "detached")
                folder.mkdir()
                moved.write_bytes(b"other content")
            else:
                os.truncate(moved, 3 * 1024**2)
            try:
                return digest(stream, **kwargs)
            finally:
                bytes_read.append(stream.tell())

        def remove():
            library_revisions.remove_revision(
                db_session, actor, saved.model_id, trial.id
            )
            stamp = moved.stat()
            os.utime(moved, ns=(stamp.st_atime_ns, stamp.st_mtime_ns + 10**10))
            monkeypatch.setattr(mounted_files, "sha256_stream", mutate_during_read)

        _interrupt_move(monkeypatch, library.id, remove)

        (count,) = bytes_read
        assert 0 < count <= trial.size_bytes + 1024**2
        assert not db_session.exec(
            select(ExternalLibraryTombstone).where(
                ExternalLibraryTombstone.source_key == key
            )
        ).all()

    @pytest.mark.parametrize("removed", [True, False])
    @pytest.mark.parametrize(
        "owner", ["catalog", "replacement", "directory", "rewrite", "restored_mtime"]
    )
    def test_removal_cannot_reserve_a_destination_now_owned_by_someone_else(
        self,
        db_session,
        mounted_preview,
        monkeypatch,
        owner,
        removed,
        make_file,
        make_model,
    ):
        actor, preview, library, root = mounted_preview
        saved = revisions.save(db_session, actor, preview.id)
        trial = db_session.get_one(File, saved.revision_file_id)
        original = Path(trial.path)
        folder = root / "destination"
        folder.mkdir()
        moved = original.rename(folder / "claimed.gcode")
        key = moved.relative_to(root).as_posix()

        def claim_then_remove():
            if removed:
                library_revisions.remove_revision(
                    db_session, actor, saved.model_id, trial.id
                )
            if owner == "catalog":
                make_file(
                    make_model(),
                    external=True,
                    external_library_id=library.id,
                    path=str(moved),
                    source_key=key,
                    filename=moved.name,
                    size_bytes=trial.size_bytes,
                    sha256=trial.sha256,
                )
            elif owner == "directory":
                folder.rename(root.parent / "detached")
                folder.mkdir()
                moved.write_bytes(b"belongs to someone else")
            elif owner in {"rewrite", "restored_mtime"}:
                stamp = moved.stat()
                data = moved.read_bytes()
                moved.write_bytes(bytes([data[0] ^ 1]) + data[1:])
                delta = 0 if owner == "restored_mtime" else 10**10
                os.utime(moved, ns=(stamp.st_atime_ns, stamp.st_mtime_ns + delta))
            else:
                replacement = root.parent / "other.gcode"
                replacement.write_bytes(b"belongs to someone else")
                replacement.replace(moved)

        _interrupt_move(monkeypatch, library.id, claim_then_remove)

        db_session.refresh(trial)
        assert (trial.deleted_at is not None) == removed
        assert Path(trial.path) == original
        assert not db_session.exec(
            select(ExternalLibraryTombstone).where(
                ExternalLibraryTombstone.source_key == key
            )
        ).all()

    @pytest.mark.parametrize(
        "change",
        [
            "path",
            "source_key",
            "is_external",
            "manual_promotion_only",
            "ingestion_key",
            "sha256",
        ],
    )
    def test_a_stale_move_cannot_claim_changed_ownership(
        self, db_session, mounted_preview, monkeypatch, change
    ):
        actor, preview, library, root = mounted_preview
        saved = revisions.save(db_session, actor, preview.id)
        trial = db_session.get_one(File, saved.revision_file_id)
        moved = Path(trial.path).rename(root / "unclaimed.gcode")
        value = {
            "path": str(root / "different.gcode"),
            "source_key": "different.gcode",
            "is_external": False,
            "manual_promotion_only": False,
            "ingestion_key": "slice:" + "f" * 32,
            "sha256": "a" * 64,
        }[change]

        def replace_owner():
            setattr(trial, change, value)
            db_session.commit()

        _interrupt_move(monkeypatch, library.id, replace_owner)

        db_session.refresh(trial)
        assert getattr(trial, change) == value
        assert Path(trial.path) != moved
        assert not db_session.exec(
            select(ExternalLibraryTombstone).where(
                ExternalLibraryTombstone.source_key == moved.name
            )
        ).all()

    def test_a_move_serializes_with_removal_before_updating_the_path(
        self, db_session, mounted_preview, monkeypatch, tmp_path
    ):
        actor, preview, library, root = mounted_preview
        saved = revisions.save(db_session, actor, preview.id)
        actor_id, library_id, trial_id = actor.id, library.id, saved.revision_file_id
        assert trial_id is not None
        original = Path(db_session.get_one(File, trial_id).path)
        moved = original.rename(root / "contended.gcode")
        db_session.commit()
        engine = create_engine(f"sqlite:///{tmp_path / 'moves.sqlite'}")
        event.listen(engine, "connect", _set_sqlite_pragmas)
        catalog = SQLiteSessionFactory(engine)
        attempts = []
        move = mounted_files.move_linked_file

        def remove(session):
            user = session.get_one(User, actor_id)
            library_revisions.remove_revision(session, user, saved.model_id, trial_id)

        def contested(scanner, row, **kwargs):
            with catalog.scoped_session() as deleter:
                deleter.connection().exec_driver_sql("PRAGMA busy_timeout=0")
                for connection in (scanner.connection(), deleter.connection()):
                    assert (
                        connection.exec_driver_sql("PRAGMA foreign_keys").scalar_one()
                        == 1
                    )
                    assert (
                        connection.exec_driver_sql("PRAGMA journal_mode").scalar_one()
                        == "wal"
                    )
                assert (
                    deleter.connection().connection.driver_connection
                    is not scanner.connection().connection.driver_connection
                )
                try:
                    remove(deleter)
                except OperationalError as error:
                    assert isinstance(error.orig, sqlite3.OperationalError)
                    assert error.orig.sqlite_errorcode == sqlite3.SQLITE_BUSY
                    attempts.append("blocked")
                else:
                    attempts.append("committed")
            return move(scanner, row, **kwargs)

        try:
            with engine.connect() as connection:
                source = db_session.connection().connection.driver_connection
                source.backup(connection.connection.driver_connection)
            with monkeypatch.context() as patch:
                patch.setattr(mounted_files, "move_linked_file", contested)
                summary = external_library.scan_library(
                    library_id, session_factory=catalog
                )
            assert summary["moved"] == 1
            with catalog.scoped_session() as operator:
                if attempts == ["blocked"]:
                    remove(operator)
                trial = operator.get_one(File, trial_id)
                assert trial.deleted_at is not None
                trash.restore_resource(operator, trial)
            moved.rename(original)
            summary = external_library.scan_library(library_id, session_factory=catalog)
            assert summary["moved"] == 1
            assert attempts == ["blocked"]
            with catalog.scoped_session() as check:
                row = check.get_one(File, trial_id)
                assert row.deleted_at is None and not row.is_recommended
                assert Path(row.path) == original
        finally:
            catalog.dispose()

    def test_another_trial_cannot_claim_a_reserved_name_with_the_same_bytes(
        self, db_session, equal_trials
    ):
        library_id, first, second, reserved = equal_trials
        other_path = Path(second.path)
        other_path.rename(reserved)
        with pytest.raises(FileExistsError):
            _move_to_root(db_session, second, reserved)
        db_session.rollback()

        summary = external_library.scan_library(library_id)

        assert summary["moved"] == summary["added"] == 0
        assert summary["removed"] == 1
        db_session.refresh(first)
        db_session.refresh(second)
        assert first.deleted_at is None
        assert second.deleted_at is not None
        assert Path(second.path) == other_path
        assert reserved.read_bytes() == Path(first.path).read_bytes()

    def test_follows_a_reserved_return_among_identical_moves(
        self, db_session, equal_trials
    ):
        library_id, first, second, reserved = equal_trials
        destination = Path(second.path).rename(reserved.with_name("another.gcode"))
        Path(first.path).rename(reserved)

        summary = external_library.scan_library(library_id)

        assert summary["moved"] == 2
        assert summary["removed"] == summary["added"] == 0
        db_session.refresh(first)
        db_session.refresh(second)
        assert Path(first.path) == reserved
        assert Path(second.path) == destination
        assert not first.is_recommended and not second.is_recommended

    @pytest.mark.parametrize(
        "reason", ["pending_writeback", "revision_trashed", "manual_revision"]
    )
    def test_a_move_respects_a_new_reservation(
        self, db_session, mounted_preview, reason
    ):
        actor, preview, library, root = mounted_preview
        saved = revisions.save(db_session, actor, preview.id)
        revision = db_session.get_one(File, saved.revision_file_id)
        original = revision.source_key
        moved = Path(revision.path).rename(root / "claimed.gcode")
        other = ExternalLibraryTombstone(
            library_id=library.id,
            source_key=moved.name,
            reason=reason,
            sha256="d" * 64,
        )
        db_session.add(other)
        db_session.commit()

        with pytest.raises(FileExistsError):
            _move_to_root(db_session, revision, moved)
        db_session.rollback()

        assert revision.source_key == original
        assert _guard(db_session, revision).sha256 == preview.result.sha256
        assert other.reason == reason
        assert other.sha256 == "d" * 64
        assert other.cleared_at is None

    @pytest.fixture
    def unmatched_trial(self, db_session, mounted_preview):
        actor, preview, library, root = mounted_preview
        saved = revisions.save(db_session, actor, preview.id)
        trial = db_session.get_one(File, saved.revision_file_id)
        data = Path(trial.path).read_bytes()
        absent = root / "gone.gcode"
        absent.write_bytes(b"A" * len(data))
        assert external_library.scan_library(library.id)["added"] == 1
        previous = db_session.exec(select(File).where(File.path == str(absent))).one()
        absent.unlink()
        candidate = root / "incoming" / "new.gcode"
        candidate.parent.mkdir()
        candidate.write_bytes(b"B" * len(data))
        return library.id, trial, candidate, previous.id

    @pytest.mark.parametrize("when", ["comparison", "insert"])
    @pytest.mark.parametrize("change", ["directory", "rewrite", "root"])
    def test_an_unmatched_file_cannot_publish_stale_trial_bytes(
        self, db_session, unmatched_trial, monkeypatch, change, when
    ):
        library_id, trial, candidate, _ = unmatched_trial
        compare = mounted_scan.compare_with_catalog
        actual = Path(trial.path).read_bytes()
        root = candidate.parents[1]
        detached = root.parent / "detached"
        initial = hashlib.sha256(candidate.read_bytes()).hexdigest()
        assert initial != trial.sha256
        replaced = []
        models = set(db_session.exec(select(Model.id)))

        def replace_content():
            stamp = candidate.stat()
            if change == "directory":
                candidate.parent.rename(detached)
                candidate.parent.mkdir()
            elif change == "root":
                root.rename(detached)
                shutil.copytree(detached, root)
            candidate.write_bytes(actual)
            os.utime(candidate, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
            if change == "rewrite":
                assert candidate.stat().st_ino == stamp.st_ino
            replaced.append(candidate)

        def compare_then_replace(*args, **kwargs):
            changes = compare(*args, **kwargs)
            assert str(candidate) not in changes.moves.files
            assert changes.moves.hashes[str(candidate)] == initial
            if when == "comparison":
                replace_content()
            return changes

        def inserted(_mapper, _connection, row):
            if row.path == str(candidate) and when == "insert":
                replace_content()

        event.listen(File, "after_insert", inserted)
        try:
            with monkeypatch.context() as patch:
                patch.setattr(
                    mounted_scan, "compare_with_catalog", compare_then_replace
                )
                summary = external_library.scan_library(library_id)
        finally:
            event.remove(File, "after_insert", inserted)

        assert replaced == [candidate]
        lookup = select(File).where(File.path == str(candidate))
        db_session.expire_all()
        stale = db_session.exec(lookup).all()
        assert not [row.id for row in stale if row.is_recommended]
        assert not stale
        assert set(db_session.exec(select(Model.id))) == models
        assert summary["added"] == 0
        assert summary["aborted"] == (change == "root")
        reason = (
            "root_changed_during_scan"
            if change == "root" and when == "comparison"
            else "external_file_changed"
        )
        assert summary["errors"] == [f"{candidate}: {reason}"]

        if change == "root":
            root.rename(root.parent / "replacement")
            detached.rename(root)
            candidate.write_bytes(actual)
        summary = external_library.scan_library(library_id)
        assert not summary["errors"] and summary["added"] == 1
        db_session.expire_all()
        found = db_session.exec(lookup).one()
        assert found.sha256 == trial.sha256
        assert found.id != trial.id
        assert found.manual_promotion_only and not found.is_recommended

    def test_an_unmatched_file_reuses_its_verified_comparison_digest(
        self, db_session, unmatched_trial, monkeypatch
    ):
        library_id, _, candidate, previous_id = unmatched_trial
        expected = hashlib.sha256(candidate.read_bytes()).hexdigest()
        digest = Mock(wraps=mounted_files.sha256_stream)
        monkeypatch.setattr(mounted_files, "sha256_stream", digest)

        summary = external_library.scan_library(library_id)

        db_session.expire_all()
        found = db_session.exec(select(File).where(File.path == str(candidate))).one()
        assert summary["added"] == 1 and not summary["errors"]
        assert found.id != previous_id
        assert found.sha256 == expected
        assert digest.call_count == 1
