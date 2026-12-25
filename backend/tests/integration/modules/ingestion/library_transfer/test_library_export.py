"""A library export contains exactly the bytes its manifest declares, or does not exist.

The archive is what a person takes along when they move machines. It must hold every
file the import will ask for, stay within the limits the import accepts, and fail
rather than carry content that changed underneath it.
"""

from __future__ import annotations

import hashlib
import json
import zipfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session

from app.modules.ingestion.library_transfer import (
    archive_rules,
    export_provenance,
    library_export,
)
from app.modules.library.model_views import exports as models_exports
from tests._env import use_local_storage
from tests.factories import (
    build_collection,
    build_model,
    build_user,
    grant_collection_role,
)
from tests.integration.modules.ingestion.library_transfer._archives import (
    seed_library,
)


class TestCreateArchive:
    def test_library_archive_export_preflights_import_entry_limit(
        self,
        db_session: Session,
        auth_headers: dict[str, str],
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        user, _, _ = seed_library(db_session, tmp_path)
        monkeypatch.setattr(archive_rules, "MAX_ENTRIES", 1)

        with pytest.raises(ValueError, match="archive_too_large"):
            library_export.create_archive(db_session, user)

    def test_library_archive_limit_covers_large_library_reference(self) -> None:
        assert archive_rules.MAX_ENTRIES >= 25_001

    def test_library_archive_export_rejects_changed_source_blob(
        self,
        db_session: Session,
        auth_headers: dict[str, str],
        tmp_path: Path,
    ) -> None:
        user, _, file_row = seed_library(db_session, tmp_path)
        source = Path(file_row.path)
        source.write_bytes(b"x" * file_row.size_bytes)

        with pytest.raises(ValueError, match="archive_blob_hash_mismatch"):
            library_export.create_archive(db_session, user)

    def test_library_archive_exports_external_bytes_without_using_the_vault_backend(
        self,
        db_session: Session,
        auth_headers: dict[str, str],
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        user, _, file_row = seed_library(db_session, tmp_path)
        payload = b"external portable bytes"
        source = tmp_path / "nas" / "portable.stl"
        source.parent.mkdir()
        source.write_bytes(payload)
        file_row.path = str(source)
        file_row.original_filename = source.name
        file_row.size_bytes = len(payload)
        file_row.sha256 = hashlib.sha256(payload).hexdigest()
        file_row.is_external = True
        db_session.add(file_row)
        db_session.commit()

        def active_vault_must_not_be_used():
            raise AssertionError("external path reached the active vault backend")

        monkeypatch.setattr(
            library_export, "get_backend", active_vault_must_not_be_used
        )
        monkeypatch.setattr(
            export_provenance, "get_backend", active_vault_must_not_be_used
        )

        archive_path = library_export.create_archive(db_session, user)
        try:
            with zipfile.ZipFile(archive_path) as archive:
                blob_names = [
                    name for name in archive.namelist() if name.startswith("blobs/")
                ]
                assert archive.read(blob_names[0]) == payload
        finally:
            archive_path.unlink(missing_ok=True)

    def test_library_archive_rejects_missing_external_content_before_export(
        self,
        db_session: Session,
        auth_headers: dict[str, str],
        tmp_path: Path,
    ) -> None:
        user, _, file_row = seed_library(db_session, tmp_path)
        missing = tmp_path / "nas" / "missing.stl"
        file_row.path = str(missing)
        file_row.is_external = True
        db_session.add(file_row)
        db_session.commit()

        with pytest.raises(ValueError, match="archive_blob_hash_mismatch"):
            library_export.create_archive(db_session, user)

    def test_library_archive_api_downloads_zip(
        self,
        client: TestClient,
        db_session: Session,
        auth_headers: dict[str, str],
        tmp_path: Path,
    ) -> None:
        seed_library(db_session, tmp_path)
        response = client.get("/api/v1/models/library-archive", headers=auth_headers)
        assert response.status_code == 200
        assert response.headers["content-type"] == "application/zip"
        downloaded = tmp_path / "download.zip"
        downloaded.write_bytes(response.content)
        with zipfile.ZipFile(downloaded) as archive:
            assert (
                json.loads(archive.read("manifest.json"))["format"]
                == "printstash-library-v2"
            )

    @pytest.mark.parametrize(
        ("detail", "status_code"),
        [("archive_too_large", 413), ("archive_blob_hash_mismatch", 409)],
    )
    def test_library_archive_api_reports_preflight_failure(
        self,
        client: TestClient,
        auth_headers: dict[str, str],
        monkeypatch: pytest.MonkeyPatch,
        detail: str,
        status_code: int,
    ) -> None:
        def _reject_export(*_args, **_kwargs):
            raise ValueError(detail)

        monkeypatch.setattr(library_export, "create_archive", _reject_export)
        response = client.get("/api/v1/models/library-archive", headers=auth_headers)

        assert response.status_code == status_code
        assert response.json() == {"detail": detail}

    def test_library_archive_export_does_not_build_metadata_export_first(
        self,
        db_session: Session,
        auth_headers: dict[str, str],
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        user, _, _ = seed_library(db_session, tmp_path)

        def _unexpected_export(*_args, **_kwargs):
            raise AssertionError("portable export must not materialize export_payload")

        monkeypatch.setattr(models_exports, "export_payload", _unexpected_export)
        archive_path = library_export.create_archive(db_session, user)
        try:
            with zipfile.ZipFile(archive_path) as archive:
                assert archive.getinfo("manifest.json").file_size > 0
        finally:
            archive_path.unlink(missing_ok=True)

    def test_archive_reads_related_rows_in_sets(
        self,
        db_session,
        tmp_path,
        make_user,
        make_model,
        make_collection,
        make_provenance_source,
        make_multipart_model,
        make_multipart_part,
        sql_statements,
    ):
        use_local_storage(tmp_path)
        viewer = make_user()
        shared = make_collection("Shared")
        grant_collection_role(db_session, viewer, shared)
        private = make_collection("Private")
        counts = []
        for i in range(10):
            owner = private if i % 4 == 3 else shared
            model = make_model(f"Part {i}", collection=owner)
            make_provenance_source(model, source_item_id=str(i))
            assembly = make_multipart_model(f"Assembly {i}", collection=owner)
            for j in range(1 + i % 3):
                make_multipart_part(assembly, f"Part {j}", sort_order=j)
            if i in (0, 9):
                with sql_statements.recording():
                    archive_path = library_export.create_archive(db_session, viewer)
                counts.append(
                    (sql_statements.count, sql_statements.max_bound_parameters)
                )
                try:
                    with zipfile.ZipFile(archive_path) as archive:
                        manifest = json.loads(archive.read("manifest.json"))
                    assert [row["name"] for row in manifest["multipart_models"]] == [
                        f"Assembly {n}" for n in range(i + 1) if n % 4 != 3
                    ]
                finally:
                    archive_path.unlink()
        assert counts[0] == counts[1]

    @pytest.mark.postgres
    def test_portable_archive_reads_distinct_collection_paths_on_postgres(
        self, tmp_path
    ):
        from sqlmodel import create_engine

        from app.db.migrate import run_migrations
        from tests.containers import fresh_postgres_database

        use_local_storage(tmp_path)
        url = fresh_postgres_database("portable_paths")
        run_migrations(url)
        engine = create_engine(url)
        try:
            with Session(engine) as session:
                user = build_user(session, superuser=True)
                parent = build_collection(session, "Parts")
                for i in range(3):
                    build_model(session, f"Bracket {i}", collection=parent)
                path = library_export.create_archive(session, user)
                try:
                    with zipfile.ZipFile(path) as archive:
                        rows = json.loads(archive.read("manifest.json"))["models"]
                    assert [row["collection"] for row in rows] == [parent.path] * 3
                finally:
                    path.unlink()
        finally:
            engine.dispose()
