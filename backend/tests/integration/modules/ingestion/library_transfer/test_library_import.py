"""A library import recreates the whole library, and doing it twice changes nothing.

A person imports a backup or a library they are moving. Everything attached to a Model
must arrive together, and a retry after an interruption must not duplicate any of it.
"""

from __future__ import annotations

import hashlib
import json
import zipfile
from datetime import timedelta
from pathlib import Path

import pytest
from sqlmodel import Session, select, update

from app.core.time import utcnow
from app.db.models import (
    CapacityReservation,
    DesignVersion,
    DesignVersionParent,
    File,
    FileType,
    Model,
    ModelStar,
    PrintJob,
    PrintJobState,
    User,
)
from app.modules.ingestion.library_transfer import (
    import_compositions,
    library_export,
    library_import,
)
from app.modules.printing.sent_files import prints_among
from app.modules.storage.storage_backend.runtime import get_backend
from tests.factories import (
    build_design_version,
    build_file,
    build_print_job,
    build_user,
)
from tests.integration.modules.ingestion.library_transfer._archives import (
    rewrite_manifest,
    seed_library,
)


class TestImportArchive:
    def test_preserves_operator_review_on_transferred_gcode(
        self, db_session, auth_headers, tmp_path
    ):
        user, model, _ = seed_library(db_session, tmp_path)
        path = tmp_path / "files" / model.slug / "v2" / "cube.gcode"
        path.parent.mkdir(parents=True)
        data = b"G1 X1 Y2\n"
        path.write_bytes(data)
        build_file(
            db_session,
            model,
            path=str(path),
            filename=path.name,
            size_bytes=len(data),
            sha256=hashlib.sha256(data).hexdigest(),
            manual_promotion_only=True,
        )
        archive = library_export.create_archive(db_session, user)

        def new_identity(manifest):
            manifest["models"][0].update(hash="d" * 64, slug="imported-cube")

        rewrite_manifest(archive, new_identity)
        try:
            library_import.import_archive(db_session, archive, user)
        finally:
            archive.unlink(missing_ok=True)

        revision = db_session.exec(
            select(File).where(
                File.model_id != model.id,
                File.sha256 == hashlib.sha256(data).hexdigest(),
            )
        ).one()
        assert revision.manual_promotion_only
        assert not revision.is_recommended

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

    @pytest.mark.parametrize(
        ("said", "known"), [(True, True), (False, False), (None, False)]
    )
    def test_keeps_whether_the_times_of_a_print_are_known(
        self,
        db_session: Session,
        auth_headers: dict[str, str],
        tmp_path: Path,
        said: bool | None,
        known: bool,
    ) -> None:
        """An archive made before this was kept says nothing, which proves nothing."""
        user, _model, file_row = seed_library(db_session, tmp_path)
        build_print_job(
            db_session,
            file_row,
            state=PrintJobState.COMPLETED,
            started_at=utcnow() - timedelta(hours=1),
            finished_at=utcnow(),
            start_time_known=bool(said),
            finish_time_known=bool(said),
        )
        archive_path = library_export.create_archive(db_session, user)

        def elsewhere(manifest: dict) -> None:
            manifest["models"][0]["hash"] = "f" * 64
            manifest["models"][0]["slug"] = "calibration-cube-imported"
            if said is None:
                for job in manifest["print_jobs"]:
                    del job["start_time_known"], job["finish_time_known"]

        try:
            rewrite_manifest(archive_path, elsewhere)
            library_import.import_archive(db_session, archive_path, user)
        finally:
            archive_path.unlink(missing_ok=True)

        copy = db_session.exec(
            select(PrintJob).join(Model).where(Model.hash == "f" * 64)
        ).one()
        assert copy.elapsed_known is known

    @pytest.mark.parametrize("asked", [utcnow(), None])
    def test_an_imported_failure_stays_what_it_was(
        self, db_session: Session, auth_headers: dict[str, str], tmp_path: Path, asked
    ) -> None:
        """A start that failed is a print. An upload that failed is not."""
        user, _, file_row = seed_library(db_session, tmp_path)
        build_print_job(
            db_session,
            file_row,
            state=PrintJobState.FAILED,
            start_requested_at=asked,
        )
        archive_path = library_export.create_archive(db_session, user)
        try:

            def _new_identity(manifest: dict) -> None:
                manifest["models"][0]["hash"] = "f" * 64
                manifest["models"][0]["slug"] = "imported"

            rewrite_manifest(archive_path, _new_identity)
            library_import.import_archive(db_session, archive_path, user)
        finally:
            archive_path.unlink(missing_ok=True)

        imported = db_session.exec(
            select(PrintJob.id).join(Model).where(Model.hash == "f" * 64)
        ).one()
        assert prints_among(db_session, [imported]) == ({imported} if asked else set())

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


class TestDesignHistoryTransfer:
    """A portable archive carries the Design Version graph, not just files."""

    def _branched(self, db: Session, tmp_path: Path) -> tuple[User, Model]:
        user, model, _ = seed_library(db, tmp_path)
        v1 = db.get(DesignVersion, model.active_design_version_id)
        assert v1 is not None
        v2 = build_design_version(db, model, parents=(v1,), label="Lighter")
        v3 = build_design_version(db, model, parents=(v1,), label="Braced")
        build_design_version(
            db, model, parents=(v2, v3), label="Merged", notes="Both", activate=True
        )
        for version, name in ((v2, "lighter"), (v3, "braced")):
            data = f"solid {name}\nendsolid {name}\n".encode()
            blob = tmp_path / "files" / "calibration-cube" / name / f"{name}.stl"
            blob.parent.mkdir(parents=True)
            blob.write_bytes(data)
            build_file(
                db,
                model,
                design_version=version,
                path=str(blob),
                filename=f"{name}.stl",
                size_bytes=len(data),
                sha256=hashlib.sha256(data).hexdigest(),
            )
        db.refresh(model)
        return user, model

    @staticmethod
    def _graph(db: Session, model: Model) -> list[tuple]:
        versions = db.exec(
            select(DesignVersion)
            .where(DesignVersion.model_id == model.id)
            .order_by(DesignVersion.number)  # type: ignore[arg-type]
        ).all()
        number = {version.id: version.number for version in versions}
        graph = []
        for version in versions:
            parents = db.exec(
                select(DesignVersionParent.parent_version_id)
                .where(DesignVersionParent.version_id == version.id)
                .order_by(DesignVersionParent.position)  # type: ignore[arg-type]
            ).all()
            files = db.exec(
                select(File.original_filename).where(
                    File.design_version_id == version.id
                )
            ).all()
            graph.append(
                (
                    version.number,
                    version.label,
                    version.notes,
                    [number[parent] for parent in parents],
                    sorted(files),
                    version.id == model.active_design_version_id,
                )
            )
        return graph

    def test_the_whole_history_survives_a_round_trip(
        self, db_session: Session, tmp_path: Path, auth_headers: dict[str, str]
    ) -> None:
        user, model = self._branched(db_session, tmp_path)
        exported = self._graph(db_session, model)
        archive_path = library_export.create_archive(db_session, user)
        try:
            rewrite_manifest(
                archive_path,
                lambda content: content["models"][0].update(
                    {"hash": "c" * 64, "slug": "imported-history"}
                ),
            )
            library_import.import_archive(db_session, archive_path, user)

            imported = db_session.exec(
                select(Model).where(Model.hash == "c" * 64)
            ).one()
            assert self._graph(db_session, imported) == exported
        finally:
            archive_path.unlink(missing_ok=True)

    def test_an_archive_without_history_imports_as_one_version(
        self, db_session: Session, tmp_path: Path, auth_headers: dict[str, str]
    ) -> None:
        user, _, _ = seed_library(db_session, tmp_path)
        archive_path = library_export.create_archive(db_session, user)
        try:

            def legacy(content: dict) -> None:
                portable = content["models"][0]
                portable.update({"hash": "d" * 64, "slug": "legacy-history"})
                portable.pop("design_versions")
                portable.pop("active_design_version_source_id")
                for artifact in portable["artifacts"]:
                    artifact.pop("design_version_source_id")

            rewrite_manifest(archive_path, legacy)
            library_import.import_archive(db_session, archive_path, user)

            imported = db_session.exec(
                select(Model).where(Model.hash == "d" * 64)
            ).one()
            assert self._graph(db_session, imported) == [
                (1, None, None, [], ["cube.stl"], True)
            ]
        finally:
            archive_path.unlink(missing_ok=True)
