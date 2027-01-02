"""Saved web slices follow the Model's mounted library and binding policy."""

import hashlib
import shutil
from pathlib import Path

import pytest
from sqlalchemy import event, update
from sqlmodel import col, select

from app.core.config import _overlay
from app.core.errors import OperationError
from app.core.time import utcnow
from app.db.models import (
    ExternalLibrary,
    ExternalLibraryCollectionMode,
    ExternalLibraryTombstone,
    File,
    FileType,
    Model,
    SliceStage,
    User,
)
from app.modules.administration import runtime_config
from app.modules.ingestion import ingestion, staging_cleanup
from app.modules.library import revisions as library_revisions
from app.modules.library import trash
from app.modules.slicing import revisions, service
from app.modules.sources import external_library, linked_files
from app.modules.sources.root_binding import ExternalRootBindingError
from app.modules.storage.storage_backend.local import LocalStorageBackend
from tests.factories.meshes import box_stl
from tests.factories.slicing import CONFIG, RUNNER, slice_plan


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


class TestSave:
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
