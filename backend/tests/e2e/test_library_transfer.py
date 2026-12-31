"""E2E: portable library export/import across two genuinely separate instances.

Instance A is the ``e2e_db`` fixture's on-disk SQLite DB (seeded via the real
ingest pipeline, exactly like ``test_e2e_ingest.py``). Instance B is a second,
independently created file-based SQLite engine + tmp data dir in the same
process -- ``create_archive`` and ``import_archive`` in
``app/modules/ingestion/library_transfer/`` are the real functions, but this drives them through the
real ``/api/v1/models/library-archive`` (export) and ``/library-import``
(import) HTTP endpoints, switching the app's session factory + storage
backend between the two calls (mirroring ``tests/test_backup_restore.py``'s
``backup_env`` fixture, which does the same file-based-DB-swap trick for
backup/restore).
"""

from __future__ import annotations

import hashlib
import io
from pathlib import Path

import pytest
from PIL import Image
from sqlalchemy import event
from sqlmodel import SQLModel, create_engine, select

import app.modules.storage.storage_backend.runtime as storage_runtime
from app.core.config import _overlay
from app.core.time import utcnow
from app.db.models import File, FileType, Model, PrintJobState
from app.db.session import (
    SQLiteSessionFactory,
    _set_sqlite_pragmas,
    get_session_factory,
    override_session_factory,
)
from app.modules.ingestion import ingestion
from app.modules.library import provenance, trash
from app.schemas.provenance import CaptureManifestV2
from tests.e2e._jobs import completed_job
from tests.factories import print_job_config
from tests.factories.capture import capture_source
from tests.paths import FIXTURES_DIR

FIXTURE = FIXTURES_DIR / "real_orca_ender3_benchy.gcode"


async def _setup_instance(
    api, tmp_path: Path, *, name: str, username: str
) -> dict[str, str]:
    preparation = await api.post("/api/v1/setup/session")
    assert preparation.status_code == 200, preparation.text
    api.headers["X-PrintStash-Setup-CSRF"] = preparation.json()["csrf"]
    r = await api.post(
        "/api/v1/setup",
        json={
            "username": username,
            "password": "Password123",
            "storage_backend": "local",
            "data_dir": str(tmp_path / name / "files"),
            "thumb_dir": str(tmp_path / name / "thumbs"),
        },
    )
    assert r.status_code == 201, r.text
    from app.modules.storage.storage_backend.runtime import init_backend

    init_backend()
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


def _switch_to_fresh_instance(tmp_path: Path, name: str) -> None:
    """Point the app's session factory + storage backend at a brand-new DB."""
    root = tmp_path / name
    db_file = root / "db.sqlite"
    db_file.parent.mkdir(parents=True, exist_ok=True)
    engine = create_engine(
        f"sqlite:///{db_file}", connect_args={"check_same_thread": False}
    )
    event.listen(engine, "connect", _set_sqlite_pragmas)
    SQLModel.metadata.create_all(engine)
    override_session_factory(SQLiteSessionFactory(engine))
    _overlay["db_url"] = f"sqlite:///{db_file}"
    for key in ("data_dir", "thumb_dir", "staging_dir", "backup_dir"):
        d = root / key
        d.mkdir(parents=True, exist_ok=True)
        _overlay[key] = d
    # get_backend() caches a singleton keyed to whatever data_dir was active
    # when it was first built; force it to rebuild against the new instance.
    storage_runtime._backend = None


async def _captured_model(api, session, headers: dict[str, str], item_id: str) -> dict:
    """Upload a Model, record where it was captured from, and give it a cover."""
    uploaded = await api.post(
        "/api/v1/ingest/model",
        files={
            "file": (f"part-{item_id}.stl", f"solid {item_id}".encode(), "model/stl")
        },
        data={"model_name": f"Captured {item_id}"},
        headers=headers,
    )
    await completed_job(api, uploaded, headers)
    models = (await api.get("/api/v1/models", headers=headers)).json()
    model = next(item for item in models if item["name"] == f"Captured {item_id}")
    detail = await api.get(f"/api/v1/models/{model['id']}", headers=headers)
    artifact = session.get(File, detail.json()["files"][0]["id"])
    provenance.attach_existing_artifact(
        session,
        artifact,
        provenance.ProvenanceContext(
            manifest=CaptureManifestV2.from_dict(
                {
                    "schema_version": 2,
                    "kind": "model_files",
                    "source": capture_source(
                        provider="printables",
                        canonical_url=f"https://www.printables.com/model/{item_id}",
                        source_item_id=item_id,
                    ),
                    "files": [
                        {
                            "id": f"{item_id}:part",
                            "name": artifact.original_filename,
                            "file_type": "stl",
                            "size": artifact.size_bytes,
                        }
                    ],
                    "selected_ids": [f"{item_id}:part"],
                }
            ),
            source_file_id=f"{item_id}:part",
            source_filename=artifact.original_filename,
            blob_sha256=artifact.sha256,
        ),
    )
    session.commit()
    await _upload_cover(api, headers, model["id"])
    return {"id": model["id"], "file_id": artifact.id, "name": model["name"]}


def _add_file(session, model_id: int, tmp_path: Path, filename: str) -> File:
    """Store one more Artifact in a Model, as a capture of several files does."""
    content = f"solid {filename}".encode()
    staged = tmp_path / f"{model_id}-{filename}"
    staged.write_bytes(content)
    model = session.get_one(Model, model_id)
    return ingestion.persist_artifact(
        session,
        ingestion.ArtifactCommand(
            model=model,
            design=ingestion.SourceDesign(model.hash),
            staged_path=staged,
            original_filename=filename,
            file_type=FileType.STL,
            blob_hash=hashlib.sha256(content).hexdigest(),
        ),
    )


async def _model_captured_from_one_page(
    api,
    session,
    headers: dict[str, str],
    tmp_path: Path,
    *,
    name: str,
    own: tuple[str, ...] = (),
    captured: tuple[str, ...],
    offered: tuple[str, ...] = ("left.stl", "right.stl"),
) -> dict:
    """A Model with files of its own, files captured from one page, and a cover.

    ``offered`` is what the page had, which can be more than what was captured.
    """
    first, *rest = (*own, *captured)
    uploaded = await api.post(
        "/api/v1/ingest/model",
        files={"file": (first, f"solid {first}".encode(), "model/stl")},
        data={"model_name": name},
        headers=headers,
    )
    await completed_job(api, uploaded, headers)
    models = (await api.get("/api/v1/models", headers=headers)).json()
    model_id = next(item["id"] for item in models if item["name"] == name)
    for filename in rest:
        _add_file(session, model_id, tmp_path, filename)
    manifest = CaptureManifestV2.from_dict(
        {
            "schema_version": 2,
            "kind": "model_files",
            "source": capture_source(
                provider="printables",
                canonical_url="https://www.printables.com/model/200",
                source_item_id="200",
            ),
            "files": [
                {"id": filename, "name": filename, "file_type": "stl", "size": 1}
                for filename in offered
            ],
            "selected_ids": list(captured),
        }
    )
    files = session.exec(select(File).where(File.model_id == model_id)).all()
    ids = {file.original_filename: file.id for file in files}
    for filename in captured:
        file_row = session.get(File, ids[filename])
        provenance.attach_existing_artifact(
            session,
            file_row,
            provenance.ProvenanceContext(
                manifest=manifest,
                source_file_id=filename,
                source_filename=filename,
                blob_sha256=file_row.sha256,
            ),
            imported_overrides={"title": f"My title for {name}"},
        )
    session.commit()
    await _upload_cover(api, headers, model_id)
    return {"id": model_id, "file_ids": ids}


async def _upload_cover(api, headers: dict[str, str], model_id: int) -> None:
    image = io.BytesIO()
    Image.new("RGB", (64, 48), "teal").save(image, "PNG")
    source = await _only_source(api, headers, model_id)
    current = await api.get(f"/api/v1/models/{model_id}", headers=headers)
    cover = await api.put(
        f"/api/v1/models/{model_id}/provenance/{source['id']}/cover",
        headers={**headers, "If-Match": current.headers["etag"]},
        files={"file": ("cover.png", image.getvalue(), "image/png")},
    )
    assert cover.status_code == 200, cover.text


async def _library_contents(api, headers: dict[str, str]) -> dict[str, dict[str, str]]:
    """The hash of the stored bytes of every Artifact, by Model and file name."""
    contents: dict[str, dict[str, str]] = {}
    for model in (await api.get("/api/v1/models", headers=headers)).json():
        detail = await api.get(f"/api/v1/models/{model['id']}", headers=headers)
        contents[model["name"]] = {}
        for file in detail.json()["files"]:
            stored = await api.get(
                f"/api/v1/files/{file['id']}/download", headers=headers
            )
            assert stored.status_code == 200, stored.text
            digest = hashlib.sha256(stored.content).hexdigest()
            contents[model["name"]][file["original_filename"]] = digest
    return contents


async def _export_to_an_empty_library(
    api, tmp_path: Path, headers: dict[str, str]
) -> dict[str, str]:
    """Export the library, import it into a new one, and return the new login."""
    exported = await api.get("/api/v1/models/library-archive", headers=headers)
    assert exported.status_code == 200, exported.text
    _switch_to_fresh_instance(tmp_path, "empty")
    restored = await _setup_instance(api, tmp_path, name="empty", username="owner-z")
    await _import_library(api, restored, exported.content)
    return restored


async def _only_source(api, headers: dict[str, str], model_id: int) -> dict:
    read = await api.get(f"/api/v1/models/{model_id}/provenance", headers=headers)
    assert read.status_code == 200, read.text
    (source,) = read.json()["sources"]
    return source


async def _import_library(api, headers: dict[str, str], content: bytes) -> dict:
    """Upload the archive, follow its Job, and return the counts it reports."""
    accepted = await api.post(
        "/api/v1/models/library-import",
        headers=headers,
        files={"file": ("library.zip", content, "application/zip")},
    )
    return (await completed_job(api, accepted, headers))["result"]


async def _covers_by_model(api, headers: dict[str, str]) -> dict[str, int]:
    """The status of each Model's source cover, by the name of the Model."""
    models = (await api.get("/api/v1/models", headers=headers)).json()
    statuses = {}
    for model in models:
        source = await _only_source(api, headers, model["id"])
        cover = await api.get(
            f"/api/v1/models/{model['id']}/provenance/{source['id']}/cover",
            headers=headers,
        )
        statuses[model["name"]] = cover.status_code
    return statuses


class TestLibraryTransfer:
    @pytest.mark.asyncio
    async def test_imports_the_covers_of_several_models(self, api, tmp_path, e2e_db):
        headers_a = await _setup_instance(
            api, tmp_path, name="covers-a", username="owner-a"
        )
        for item_id in ("101", "102"):
            await _captured_model(api, e2e_db, headers_a, item_id)
        exported = await api.get("/api/v1/models/library-archive", headers=headers_a)
        _switch_to_fresh_instance(tmp_path, "covers-b")
        headers_b = await _setup_instance(
            api, tmp_path, name="covers-b", username="owner-b"
        )

        counts = await _import_library(api, headers_b, exported.content)

        assert counts["created_models"] == 2
        assert await _covers_by_model(api, headers_b) == {
            "Captured 101": 200,
            "Captured 102": 200,
        }

    @pytest.mark.asyncio
    async def test_imports_a_cover_together_with_print_history(
        self, api, tmp_path, e2e_db
    ):
        headers_a = await _setup_instance(
            api, tmp_path, name="history-a", username="owner-a"
        )
        model = await _captured_model(api, e2e_db, headers_a, "103")
        e2e_db.add(
            print_job_config(
                model_id=model["id"],
                file_id=model["file_id"],
                remote_filename="part.gcode",
                printer_name="Voron 2.4",
                state=PrintJobState.COMPLETED,
                source="external",
                started_at=utcnow(),
                finished_at=utcnow(),
            )
        )
        e2e_db.commit()
        exported = await api.get("/api/v1/models/library-archive", headers=headers_a)
        _switch_to_fresh_instance(tmp_path, "history-b")
        headers_b = await _setup_instance(
            api, tmp_path, name="history-b", username="owner-b"
        )

        counts = await _import_library(api, headers_b, exported.content)

        assert counts["imported_jobs"] == 1
        assert await _covers_by_model(api, headers_b) == {"Captured 103": 200}

    @pytest.mark.asyncio
    async def test_reimports_an_artifact_that_was_moved_to_trash(
        self, api, tmp_path, e2e_db
    ):
        headers = await _setup_instance(
            api, tmp_path, name="trash-a", username="owner-a"
        )
        first = await _captured_model(api, e2e_db, headers, "104")
        await _captured_model(api, e2e_db, headers, "105")
        exported = await api.get("/api/v1/models/library-archive", headers=headers)
        removed = await api.delete(
            f"/api/v1/models/{first['id']}/files/{first['file_id']}", headers=headers
        )
        assert removed.status_code in {200, 204}, removed.text

        counts = await _import_library(api, headers, exported.content)

        assert counts["created_files"] == 1
        assert counts["skipped_files"] == 1
        detail = await api.get(f"/api/v1/models/{first['id']}", headers=headers)
        assert [file["original_filename"] for file in detail.json()["files"]] == [
            "part-104.stl"
        ]

    @pytest.mark.asyncio
    async def test_reimport_restores_a_model_that_was_moved_to_trash(
        self, api, tmp_path, e2e_db
    ):
        """An upload of the same bytes restores the Model too."""
        headers = await _setup_instance(
            api, tmp_path, name="trashed-model", username="owner-a"
        )
        first = await _captured_model(api, e2e_db, headers, "106")
        await _captured_model(api, e2e_db, headers, "107")
        exported = await api.get("/api/v1/models/library-archive", headers=headers)
        url = f"/api/v1/models/{first['id']}"
        current = await api.get(url, headers=headers)
        renamed = await api.patch(
            url,
            headers={**headers, "If-Match": current.headers["etag"]},
            json={"name": "My own name"},
        )
        assert renamed.status_code == 200, renamed.text
        removed = await api.delete(url, headers=headers)
        assert removed.status_code in {200, 204}, removed.text

        counts = await _import_library(api, headers, exported.content)

        assert counts == {
            "created_models": 0,
            "created_files": 0,
            "skipped_files": 2,
            "imported_jobs": 0,
        }
        assert await _covers_by_model(api, headers) == {
            "My own name": 200,
            "Captured 107": 200,
        }

    @pytest.mark.asyncio
    async def test_dxf_original_survives_portable_library_transfer(
        self, api, tmp_path, e2e_db
    ):
        del e2e_db
        headers_a = await _setup_instance(
            api, tmp_path, name="dxf-source", username="dxf-owner-a"
        )
        original = b"0\nSECTION\n2\nENTITIES\n0\nENDSEC\n0\nEOF\n"
        uploaded = await api.post(
            "/api/v1/ingest/model",
            files={"file": ("portable.dxf", original, "image/vnd.dxf")},
            data={"model_name": "Portable Drawing"},
            headers=headers_a,
        )
        await completed_job(api, uploaded, headers_a)
        exported = await api.get("/api/v1/models/library-archive", headers=headers_a)
        assert exported.status_code == 200, exported.text

        _switch_to_fresh_instance(tmp_path, "dxf-target")
        headers_b = await _setup_instance(
            api, tmp_path, name="dxf-target", username="dxf-owner-b"
        )
        imported = await api.post(
            "/api/v1/models/library-import",
            headers=headers_b,
            files={"file": ("library.zip", exported.content, "application/zip")},
        )
        await completed_job(api, imported, headers_b)
        models = (await api.get("/api/v1/models", headers=headers_b)).json()
        model = next(item for item in models if item["name"] == "Portable Drawing")
        detail = await api.get(f"/api/v1/models/{model['id']}", headers=headers_b)
        assert detail.status_code == 200, detail.text
        file_row = detail.json()["files"][0]
        assert file_row["file_type"] == "dxf"
        downloaded = await api.get(
            f"/api/v1/files/{file_row['id']}/download", headers=headers_b
        )
        assert downloaded.content == original

    @pytest.mark.critical
    @pytest.mark.asyncio
    async def test_export_from_instance_a_import_into_instance_b_preserves_everything(
        self, api, tmp_path, e2e_db
    ):
        # -- Instance A: seed via the real pipeline -----------------------------
        headers_a = await _setup_instance(
            api, tmp_path, name="instance-a", username="owner-a"
        )

        upload = await api.post(
            "/api/v1/ingest/orca",
            files={"file": (FIXTURE.name, FIXTURE.read_bytes(), "text/plain")},
            data={"model_name": "Transfer Benchy"},
            headers=headers_a,
        )
        await completed_job(api, upload, headers_a)

        models = (await api.get("/api/v1/models", headers=headers_a)).json()
        model = next(m for m in models if m["name"] == "Transfer Benchy")
        model_id = model["id"]

        # Favorite it.
        star = await api.put(f"/api/v1/models/{model_id}/star", headers=headers_a)
        assert star.status_code == 200, star.text

        # A saved view.
        view = await api.post(
            "/api/v1/saved-views",
            headers=headers_a,
            json={"name": "My Benchies", "filters": {"q": "benchy", "favorites": True}},
        )
        assert view.status_code == 201, view.text

        # Print history: seed directly (no printer emulator needed for a transfer
        # test) exactly like test_e2e_notifications.py does for a terminal job.
        detail = (await api.get(f"/api/v1/models/{model_id}", headers=headers_a)).json()
        file_id = detail["files"][0]["id"]
        job = print_job_config(
            model_id=model_id,
            file_id=file_id,
            remote_filename="transfer-benchy.gcode",
            printer_name="Voron 2.4",
            state=PrintJobState.COMPLETED,
            source="external",
            progress=1.0,
            actual_duration_s=3600,
            filament_used_g=15.5,
            started_at=utcnow(),
            finished_at=utcnow(),
        )
        e2e_db.add(job)
        e2e_db.commit()

        artifact = e2e_db.get(File, file_id)
        assert artifact is not None
        capture = CaptureManifestV2.from_dict(
            {
                "schema_version": 2,
                "kind": "model_files",
                "source": {
                    "provider": "printables",
                    "canonical_url": "https://www.printables.com/model/transfer-benchy",
                    "source_item_id": "transfer-benchy",
                    "source_revision": "r1",
                    "adapter_version": "e2e-adapter-1",
                    "fields": {
                        "title": {"value": "Transfer Benchy", "origin": "confirmed"}
                    },
                },
                "files": [
                    {
                        "id": "transfer-benchy:gcode",
                        "name": artifact.original_filename,
                        "file_type": "gcode",
                        "size": artifact.size_bytes,
                    }
                ],
                "selected_ids": ["transfer-benchy:gcode"],
            }
        )
        provenance.attach_existing_artifact(
            e2e_db,
            artifact,
            provenance.ProvenanceContext(
                manifest=capture,
                source_file_id="transfer-benchy:gcode",
                source_filename=artifact.original_filename,
                blob_sha256=artifact.sha256,
            ),
            imported_overrides={"title": "My Benchy"},
        )
        e2e_db.commit()

        export = await api.get("/api/v1/models/library-archive", headers=headers_a)
        assert export.status_code == 200, export.text
        archive_bytes = export.content
        assert archive_bytes[:2] == b"PK"  # a real zip

        # -- Instance B: a genuinely separate DB + storage tree ------------------
        _switch_to_fresh_instance(tmp_path, "instance-b")
        headers_b = await _setup_instance(
            api, tmp_path, name="instance-b", username="owner-b"
        )

        imported = await api.post(
            "/api/v1/models/library-import",
            headers=headers_b,
            files={
                "file": ("printstash-library-v1.zip", archive_bytes, "application/zip")
            },
        )
        counts = (await completed_job(api, imported, headers_b))["result"]
        assert counts["created_models"] == 1
        assert counts["created_files"] == 1
        assert counts["imported_jobs"] == 1

        # Model survives, with its metadata.
        models_b = (await api.get("/api/v1/models", headers=headers_b)).json()
        model_b = next(m for m in models_b if m["name"] == "Transfer Benchy")
        assert model_b["starred"] is True  # favorite followed the archive

        # Saved view survives.
        views_b = (await api.get("/api/v1/saved-views", headers=headers_b)).json()
        assert any(v["name"] == "My Benchies" for v in views_b)
        saved = next(v for v in views_b if v["name"] == "My Benchies")
        assert saved["filters"]["q"] == "benchy"
        assert saved["filters"]["favorites"] is True

        # Print job history survives.
        history_b = (
            await api.get(
                f"/api/v1/models/{model_b['id']}/print-jobs", headers=headers_b
            )
        ).json()
        assert len(history_b) == 1
        assert history_b[0]["printer_name"] == "Voron 2.4"
        assert history_b[0]["filament_used_g"] == 15.5

        provenance_b = (
            await api.get(
                f"/api/v1/models/{model_b['id']}/provenance", headers=headers_b
            )
        ).json()
        assert (
            provenance_b["sources"][0]["captures"][0]["adapter_version"]
            == "e2e-adapter-1"
        )
        assert provenance_b["sources"][0]["fields"][0]["effective_value"] == "My Benchy"

    @pytest.mark.asyncio
    async def test_reimporting_the_same_archive_is_idempotent(
        self, api, tmp_path, e2e_db
    ):
        headers_a = await _setup_instance(
            api, tmp_path, name="idem-a", username="owner-a"
        )
        upload = await api.post(
            "/api/v1/ingest/orca",
            files={"file": (FIXTURE.name, FIXTURE.read_bytes(), "text/plain")},
            data={"model_name": "Idempotent Benchy"},
            headers=headers_a,
        )
        await completed_job(api, upload, headers_a)

        export = await api.get("/api/v1/models/library-archive", headers=headers_a)
        archive_bytes = export.content

        _switch_to_fresh_instance(tmp_path, "idem-b")
        headers_b = await _setup_instance(
            api, tmp_path, name="idem-b", username="owner-b"
        )

        first = await api.post(
            "/api/v1/models/library-import",
            headers=headers_b,
            files={"file": ("archive.zip", archive_bytes, "application/zip")},
        )
        first_status = await completed_job(api, first, headers_b)
        assert first_status["result"]["created_models"] == 1

        second = await api.post(
            "/api/v1/models/library-import",
            headers=headers_b,
            files={"file": ("archive.zip", archive_bytes, "application/zip")},
        )
        second_status = await completed_job(api, second, headers_b)
        assert second_status["result"] == {
            "created_models": 0,
            "created_files": 0,
            "skipped_files": 1,
            "imported_jobs": 0,
        }

        models_b = (await api.get("/api/v1/models", headers=headers_b)).json()
        matching = [m for m in models_b if m["name"] == "Idempotent Benchy"]
        assert len(matching) == 1


class TestEveryExportImports:
    """A full export is a backup, so an empty library must be able to import it."""

    @pytest.mark.asyncio
    async def test_restores_a_library_that_overlapped_with_an_earlier_import(
        self, api, tmp_path, e2e_db
    ):
        """The overlapping file keeps its first link, so the page is only half linked."""
        headers = await _setup_instance(api, tmp_path, name="one", username="owner-a")
        await _model_captured_from_one_page(
            api,
            e2e_db,
            headers,
            tmp_path,
            name="Both",
            captured=("left.stl", "right.stl"),
        )
        archive = await api.get("/api/v1/models/library-archive", headers=headers)
        _switch_to_fresh_instance(tmp_path, "two")
        headers = await _setup_instance(api, tmp_path, name="two", username="owner-b")
        with get_session_factory().scoped_session() as session:
            await _model_captured_from_one_page(
                api,
                session,
                headers,
                tmp_path,
                name="Mine",
                own=("own.stl",),
                captured=("left.stl",),
                offered=("left.stl",),
            )
        overlap = await _import_library(api, headers, archive.content)
        assert overlap["provenance_conflicts"] == 1
        before = await _library_contents(api, headers)

        restored = await _export_to_an_empty_library(api, tmp_path, headers)

        assert await _library_contents(api, restored) == before
        assert await _covers_by_model(api, restored) == {"Both": 200, "Mine": 200}

    @pytest.mark.asyncio
    @pytest.mark.parametrize("purged", [False, True], ids=["in-trash", "purged"])
    async def test_restores_a_library_that_lost_one_captured_file(
        self, api, tmp_path, e2e_db, purged
    ):
        headers = await _setup_instance(api, tmp_path, name="one", username="owner-a")
        model = await _model_captured_from_one_page(
            api,
            e2e_db,
            headers,
            tmp_path,
            name="Both",
            captured=("left.stl", "right.stl"),
        )
        removed = await api.delete(
            f"/api/v1/models/{model['id']}/files/{model['file_ids']['right.stl']}",
            headers=headers,
        )
        assert removed.status_code in {200, 204}, removed.text
        e2e_db.rollback()
        if purged:
            assert trash.gc_soft_deleted(retention_days=0)["rows"] == 1
        before = await _library_contents(api, headers)
        assert list(before["Both"]) == ["left.stl"]

        restored = await _export_to_an_empty_library(api, tmp_path, headers)

        assert await _library_contents(api, restored) == before
        (imported,) = (await api.get("/api/v1/models", headers=restored)).json()
        source = await _only_source(api, restored, imported["id"])
        assert source["canonical_url"] == "https://www.printables.com/model/200"
        assert await _covers_by_model(api, restored) == {"Both": 200}

    @pytest.mark.asyncio
    async def test_restores_a_library_that_took_only_some_files_of_a_page(
        self, api, tmp_path, e2e_db
    ):
        headers = await _setup_instance(api, tmp_path, name="one", username="owner-a")
        await _model_captured_from_one_page(
            api, e2e_db, headers, tmp_path, name="Some", captured=("left.stl",)
        )
        before = await _library_contents(api, headers)

        restored = await _export_to_an_empty_library(api, tmp_path, headers)

        assert await _library_contents(api, restored) == before
        assert await _covers_by_model(api, restored) == {"Some": 200}

    @pytest.mark.asyncio
    async def test_restores_a_library_with_a_resin_print_file(
        self, api, tmp_path, e2e_db
    ):
        headers = await _setup_instance(api, tmp_path, name="one", username="owner-a")
        uploaded = await api.post(
            "/api/v1/ingest/model",
            files={
                "file": ("plate.ctb", b"resin plate", "application/octet-stream"),
            },
            data={"model_name": "Resin plate"},
            headers=headers,
        )
        await completed_job(api, uploaded, headers)
        before = await _library_contents(api, headers)
        assert list(before["Resin plate"]) == ["plate.ctb"]

        restored = await _export_to_an_empty_library(api, tmp_path, headers)

        assert await _library_contents(api, restored) == before
