"""A library import recreates the whole library, and doing it twice changes nothing.

A person imports a backup or a library they are moving. Everything attached to a Model
must arrive together, and a retry after an interruption must not duplicate any of it.
"""

from __future__ import annotations

import json
import zipfile
from pathlib import Path

import pytest
from sqlmodel import Session, select, update

from app.core.time import utcnow
from app.db.models import (
    CapacityReservation,
    File,
    FileType,
    Model,
    ModelStar,
    PrintJob,
    PrintJobState,
)
from app.modules.ingestion.library_transfer import (
    import_compositions,
    library_export,
    library_import,
)
from app.modules.storage.storage_backend.runtime import get_backend
from tests.factories import (
    build_print_job,
    build_user,
)
from tests.integration.modules.ingestion.library_transfer._archives import (
    rewrite_manifest,
    seed_library,
)


class TestImportArchive:
    def test_a_library_import_recreates_everything_attached_to_the_model(
        self, db_session: Session, auth_headers: dict[str, str], tmp_path: Path
    ) -> None:
        """A manifest hash the target DB has never seen: the 'model not found'
        branch creates a new model/file, and the starred flag + a print job
        carry over with it.

        The archive gets a hash and slug the database has never seen. Both are unique,
        so this simulates the separate vault that a fresh target always is.
        """
        user, model, file_row = seed_library(db_session, tmp_path)
        db_session.add(ModelStar(user_id=user.id, model_id=model.id))
        build_print_job(
            db_session,
            file_row,
            remote_filename="cube.gcode",
            state=PrintJobState.COMPLETED,
            source="manual",
            started_at=utcnow(),
            finished_at=utcnow(),
        )

        archive_path = library_export.create_archive(db_session, user)
        try:

            def _new_identity(manifest: dict) -> None:
                manifest["models"][0]["hash"] = "f" * 64
                manifest["models"][0]["slug"] = "calibration-cube-imported"

            rewrite_manifest(archive_path, _new_identity)

            result = library_import.import_archive(db_session, archive_path, user)
            assert result["created_models"] == 1
            assert result["created_files"] == 1
            assert result["skipped_files"] == 0
            assert result["imported_jobs"] == 1

            new_model = db_session.exec(
                select(Model).where(Model.hash == "f" * 64)
            ).one()
            assert (
                db_session.exec(
                    select(ModelStar).where(
                        ModelStar.user_id == user.id, ModelStar.model_id == new_model.id
                    )
                ).first()
                is not None
            )
            assert (
                db_session.exec(
                    select(PrintJob).where(PrintJob.model_id == new_model.id)
                ).first()
                is not None
            )

            result2 = library_import.import_archive(db_session, archive_path, user)
            assert result2["imported_jobs"] == 0
        finally:
            archive_path.unlink(missing_ok=True)

    @pytest.mark.parametrize("file_type", FileType)
    def test_brings_back_an_artifact_of_every_file_type(
        self, db_session, auth_headers, tmp_path, file_type
    ):
        user, _, file_row = seed_library(db_session, tmp_path)
        file_row.file_type = file_type
        file_row.original_filename = f"part.{file_type.value}"
        db_session.add(file_row)
        db_session.commit()
        archive_path = library_export.create_archive(db_session, user)
        rewrite_manifest(
            archive_path,
            lambda manifest: manifest["models"][0].update({"hash": "e" * 64}),
        )

        result = library_import.import_archive(db_session, archive_path, user)

        assert result["created_files"] == 1
        imported = db_session.exec(
            select(File)
            .join(Model, Model.id == File.model_id)
            .where(Model.hash == "e" * 64)
        ).one()
        assert imported.file_type is file_type
        assert imported.original_filename == file_row.original_filename
        assert get_backend().read_bytes(imported.path) == get_backend().read_bytes(
            file_row.path
        )

    def test_re_importing_the_same_archive_changes_nothing(
        self, db_session: Session, auth_headers: dict[str, str], tmp_path: Path
    ) -> None:
        user, _, file_row = seed_library(db_session, tmp_path)
        archive_path = library_export.create_archive(db_session, user)
        try:
            with zipfile.ZipFile(archive_path) as archive:
                manifest = json.loads(archive.read("manifest.json"))
                assert manifest["format"] == "printstash-library-v2"
                artifact = manifest["models"][0]["artifacts"][0]
                assert artifact["sha256"] == file_row.sha256
                assert (
                    archive.read(artifact["entry"]) == Path(file_row.path).read_bytes()
                )
            result = library_import.import_archive(db_session, archive_path, user)
            assert result == {
                "created_models": 0,
                "created_files": 0,
                "skipped_files": 1,
                "imported_jobs": 0,
            }
        finally:
            archive_path.unlink(missing_ok=True)

    def test_reports_its_own_error_from_a_session_that_has_written(
        self, backup_env, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The space held for the import is released on a second connection, which would
        wait on the failed session and replace its error with a locked database.
        """
        with backup_env.new_session() as session:
            build_user(session, "owner", superuser=True)
            user, _, _ = seed_library(session, tmp_path)
            archive_path = library_export.create_archive(session, user)

            def write_then_fail(db: Session, *_args: object, **_kwargs: object) -> None:
                db.exec(update(Model).values(name="Half written"))
                raise RuntimeError("composition failed")

            monkeypatch.setattr(
                import_compositions, "import_compositions", write_then_fail
            )

            with pytest.raises(RuntimeError, match="composition failed"):
                library_import.import_archive(session, archive_path, user)

            assert session.exec(select(CapacityReservation)).all() == []
            names = session.exec(select(Model.name)).all()
            assert names == ["Calibration cube"]
