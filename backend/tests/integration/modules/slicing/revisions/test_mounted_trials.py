"""A change of filename, contents or visibility cannot approve an experimental slice."""

import hashlib
from pathlib import Path

import pytest
from sqlmodel import select

from app.db.models import ExternalLibraryTombstone, File, FileRevisionStatus, Model
from app.modules.library import revisions as library_revisions
from app.modules.library import trash
from app.modules.library.source_tombstones import PendingWriteback
from app.modules.slicing import revisions, service
from app.modules.sources import external_library


class TestMountedTrials:
    def test_later_discovery_retains_review_for_replaced_slice_bytes(
        self, db_session, mounted_preview
    ):
        actor, preview, library, root = mounted_preview
        saved = revisions.save(db_session, actor, preview.id)
        trial = db_session.get_one(File, saved.revision_file_id)
        original = Path(trial.path)
        copy = root / "sibling" / "unseen.gcode"
        copy.parent.mkdir()
        original_bytes = original.read_bytes()
        copy.write_bytes(original_bytes)
        original.write_bytes(original_bytes + b"; another program\n")
        partial = external_library.scan_library(
            library.id, relative_path="Parts/Clamps"
        )
        assert not partial["errors"] and partial["updated"] == 1
        db_session.refresh(trial)
        assert trial.sha256 != preview.result.sha256

        result = external_library.scan_library(library.id)

        assert not result["errors"] and result["added"] == 1
        later = db_session.exec(select(File).where(File.path == str(copy))).one()
        assert later.sha256 == preview.result.sha256
        assert later.id != trial.id
        assert not later.is_recommended
        assert later.manual_promotion_only
        assert later.revision_status == FileRevisionStatus.NEEDS_TEST

    def test_restoring_after_rediscovery_reclaims_the_trial_for_refresh(
        self, db_session, mounted_preview, client, auth_headers
    ):
        actor, preview, library, _ = mounted_preview
        saved = revisions.save(db_session, actor, preview.id)
        trial = db_session.get_one(File, saved.revision_file_id)
        library_revisions.remove_revision(db_session, actor, saved.model_id, trial.id)
        response = client.post(
            f"/api/v1/libraries/{library.id}/rediscover",
            json={"source_key": trial.source_key},
            headers=auth_headers,
        )
        assert response.json() == {"cleared": True}
        trash.restore_resource(db_session, trial)
        trial.is_recommended = True
        trial.revision_status = FileRevisionStatus.KNOWN_GOOD
        db_session.commit()
        path = Path(trial.path)
        contents = path.read_bytes() + b"; replacement\n"
        path.write_bytes(contents)

        result = external_library.scan_library(library.id)

        assert not result["errors"] and result["updated"] == 1
        db_session.refresh(trial)
        assert trial.sha256 == hashlib.sha256(contents).hexdigest()
        assert trial.revision_status == FileRevisionStatus.NEEDS_TEST
        assert not trial.is_recommended
        guard = db_session.exec(
            select(ExternalLibraryTombstone).where(
                ExternalLibraryTombstone.library_id == library.id,
                ExternalLibraryTombstone.source_key == trial.source_key,
            )
        ).one()
        assert guard.sha256 == trial.sha256
        assert guard.cleared_at is None and guard.reason == "manual_revision"

    @pytest.mark.parametrize("published", [True, False])
    def test_rediscovery_leaves_an_active_publication_reserved(
        self, db_session, mounted_preview, client, auth_headers, published
    ):
        actor, preview, library, _ = mounted_preview
        if published:
            saved = revisions.save(db_session, actor, preview.id)
            trial = db_session.get_one(File, saved.revision_file_id)
            source_key = trial.source_key
        else:
            source_key = "pending.gcode"
            PendingWriteback(library.id, source_key, preview.result.sha256).reserve(
                db_session
            )
            db_session.commit()

        response = client.post(
            f"/api/v1/libraries/{library.id}/rediscover",
            json={"source_key": source_key},
            headers=auth_headers,
        )

        assert response.status_code == 200
        assert response.json() == {"cleared": False}
        db_session.expire_all()
        guard = db_session.exec(
            select(ExternalLibraryTombstone).where(
                ExternalLibraryTombstone.library_id == library.id,
                ExternalLibraryTombstone.source_key == source_key,
            )
        ).one()
        assert guard.sha256 == preview.result.sha256 and guard.cleared_at is None

    def test_restoring_a_rediscovered_trial_never_adopts_another_revision(
        self, db_session, mounted_preview, client, auth_headers
    ):
        actor, preview, library, _ = mounted_preview
        saved = revisions.save(db_session, actor, preview.id)
        trial = db_session.get_one(File, saved.revision_file_id)
        library_revisions.remove_revision(db_session, actor, saved.model_id, trial.id)
        cleared = client.post(
            f"/api/v1/libraries/{library.id}/rediscover",
            json={"source_key": trial.source_key},
            headers=auth_headers,
        )
        assert cleared.json() == {"cleared": True}
        result = external_library.scan_library(library.id)
        assert not result["errors"] and result["added"] == 1

        response = client.post(
            f"/api/v1/admin/files/{trial.id}/restore", headers=auth_headers
        )

        assert response.status_code == 409, response.text
        assert response.json()["detail"] == "slicing_trial_path_in_use"
        db_session.expire_all()
        assert trial.deleted_at is not None
        owners = db_session.exec(select(File).where(File.path == trial.path)).all()
        live = [row for row in owners if row.deleted_at is None]
        assert len(live) == 1 and live[0].id != trial.id
        assert live[0].manual_promotion_only and not live[0].is_recommended

    def test_rediscovery_after_model_purge_keeps_the_surviving_gcode_under_review(
        self, db_session, mounted_preview, client, auth_headers
    ):
        actor, preview, library, _ = mounted_preview
        saved = revisions.save(db_session, actor, preview.id)
        trial = db_session.get_one(File, saved.revision_file_id)
        key, path = trial.source_key, Path(trial.path)
        model = db_session.get_one(Model, saved.model_id)
        trash.soft_delete_model(db_session, model)
        trash.hard_delete_model(db_session, model)
        db_session.commit()
        db_session.expire_all()
        assert path.is_file()
        assert db_session.get(File, saved.revision_file_id) is None
        before = external_library.scan_library(library.id)
        assert not before["errors"] and before["added"] == 0

        cleared = client.post(
            f"/api/v1/libraries/{library.id}/rediscover",
            json={"source_key": key},
            headers=auth_headers,
        )

        assert cleared.json() == {"cleared": True}
        result = external_library.scan_library(library.id)
        assert not result["errors"] and result["added"] == 1
        found = db_session.exec(select(File).where(File.path == str(path))).one()
        assert found.ingestion_key != f"slice:{preview.id}"
        assert found.sha256 == preview.result.sha256
        assert found.revision_status == FileRevisionStatus.NEEDS_TEST
        assert found.manual_promotion_only and not found.is_recommended

    def test_a_move_match_cannot_recommend_rediscovered_trial_bytes(
        self, db_session, mounted_preview, client, auth_headers
    ):
        actor, preview, library, root = mounted_preview
        export = root / "export.gcode"
        chunks, _ = service.open_download(db_session, actor, preview.id)
        export.write_bytes(b"".join(chunks))
        assert external_library.scan_library(library.id)["added"] == 1
        indexed = db_session.exec(select(File).where(File.path == str(export))).one()
        assert indexed.is_recommended and not indexed.manual_promotion_only
        saved = revisions.save(db_session, actor, preview.id)
        trial = db_session.get_one(File, saved.revision_file_id)
        key, path = trial.source_key, Path(trial.path)
        model = db_session.get_one(Model, saved.model_id)
        trash.soft_delete_model(db_session, model)
        trash.hard_delete_model(db_session, model)
        db_session.commit()
        export.unlink()
        cleared = client.post(
            f"/api/v1/libraries/{library.id}/rediscover",
            json={"source_key": key},
            headers=auth_headers,
        )
        assert cleared.json() == {"cleared": True}

        result = external_library.scan_library(library.id)

        assert not result["errors"] and result["moved"] == 1
        db_session.refresh(indexed)
        assert indexed.path == str(path) and indexed.sha256 == preview.result.sha256
        assert not indexed.is_recommended
        assert indexed.manual_promotion_only
        assert indexed.revision_status == FileRevisionStatus.NEEDS_TEST
        assert indexed.ingestion_key != f"slice:{preview.id}"

    def test_renaming_a_reviewed_trial_preserves_the_operators_choice(
        self, db_session, mounted_preview, client, auth_headers
    ):
        actor, preview, library, _ = mounted_preview
        saved = revisions.save(db_session, actor, preview.id)
        trial = db_session.get_one(File, saved.revision_file_id)
        version = trial.design_version_id
        response = client.patch(
            f"/api/v1/models/{saved.model_id}/files/{trial.id}/revision",
            json={"revision_status": "known_good", "is_recommended": True},
            headers=auth_headers,
        )
        assert response.status_code == 200
        source = Path(trial.path)
        renamed = source.rename(source.with_name("reviewed.gcode"))

        result = external_library.scan_library(library.id)

        assert not result["errors"] and result["moved"] == 1
        db_session.refresh(trial)
        assert trial.path == str(renamed) and trial.sha256 == preview.result.sha256
        assert trial.design_version_id == version
        assert trial.manual_promotion_only and trial.is_recommended
        assert trial.revision_status == FileRevisionStatus.KNOWN_GOOD
