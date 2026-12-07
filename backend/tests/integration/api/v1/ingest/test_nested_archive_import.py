"""Archives inside an uploaded archive are reviewed and imported as folders.

The uploaded archive is layer 1. Its inner archives open, up to the shared
``VAULT_MAX_ARCHIVE_LAYERS`` setting, as folders of the same review; one that
cannot open is listed as skipped with its reason. Selected models import into
collections named after each archive, exactly as folders do.
"""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session, select

from app.core.config import _overlay
from app.db.models import Collection, File, IngestRequest, Model
from tests._env import use_local_storage
from tests.factories.content import (
    binary_stl,
    rar_bytes,
    seven_zip_bytes,
    tar_bytes,
    zip_bytes,
)
from tests.integration.api.v1._ingest_assertions import drain_work

TOP = binary_stl(triangles=4)
ARM = binary_stl(triangles=5)
HAND = binary_stl(triangles=6)
DEEP = binary_stl(triangles=7)


def _bundle() -> bytes:
    """``bundle.zip`` › ``parts/arm.rar`` › ``hand.7z`` › ``deep.zip``."""
    layer4 = zip_bytes({"deep.stl": DEEP})
    layer3 = seven_zip_bytes({"v2/hand.stl": HAND, "deep.zip": layer4})
    layer2 = rar_bytes({"arm.stl": ARM, "hand.7z": layer3})
    return zip_bytes({"top.stl": TOP, "parts/arm.rar": layer2})


def _completed(client: TestClient, response, headers: dict[str, str]) -> dict:
    assert response.status_code == 202, response.text
    drain_work()
    job = client.get(f"/api/v1/jobs/{response.json()['job_id']}", headers=headers)
    assert job.status_code == 200, job.text
    return job.json()


def _review(
    client: TestClient, headers: dict[str, str], name: str, data: bytes
) -> dict:
    job = _completed(
        client,
        client.post(
            "/api/v1/ingest/archive/inspect",
            headers=headers,
            files={"file": (name, data, "application/octet-stream")},
        ),
        headers,
    )
    assert job["state"] == "completed", job
    return job["result"]


def _import(
    client: TestClient, headers: dict[str, str], manifest: dict, names: list[str]
) -> dict:
    return _completed(
        client,
        client.post(
            f"/api/v1/ingest/archive/{manifest['archive_id']}/select",
            headers=headers,
            json={"names": names},
        ),
        headers,
    )


def _collection_of(db_session: Session, filename: str) -> str:
    file = db_session.exec(select(File).where(File.original_filename == filename)).one()
    model = db_session.get(Model, file.model_id)
    assert model is not None and model.collection_id is not None
    collection = db_session.get(Collection, model.collection_id)
    assert collection is not None
    return collection.path


class TestNestedReview:
    def test_lists_models_from_every_opened_layer(
        self, tmp_path: Path, client: TestClient, auth_headers: dict[str, str]
    ) -> None:
        use_local_storage(tmp_path)

        manifest = _review(client, auth_headers, "bundle.zip", _bundle())

        assert sorted(e["name"] for e in manifest["entries"] if e["file_type"]) == [
            "parts/arm.rar/arm.stl",
            "parts/arm.rar/hand.7z/v2/hand.stl",
            "top.stl",
        ]

    def test_reports_the_opened_archives_with_their_layers(
        self, tmp_path: Path, client: TestClient, auth_headers: dict[str, str]
    ) -> None:
        use_local_storage(tmp_path)

        manifest = _review(client, auth_headers, "bundle.zip", _bundle())

        assert manifest["archive_layers"] == 3
        assert manifest["expanded_archives"] == [
            {"path": "parts/arm.rar", "layer": 2},
            {"path": "parts/arm.rar/hand.7z", "layer": 3},
        ]

    def test_reports_a_fourth_layer_as_skipped(
        self, tmp_path: Path, client: TestClient, auth_headers: dict[str, str]
    ) -> None:
        use_local_storage(tmp_path)

        manifest = _review(client, auth_headers, "bundle.zip", _bundle())

        assert manifest["skipped_archives"] == [
            {
                "path": "parts/arm.rar/hand.7z/deep.zip",
                "layer": 4,
                "size_bytes": len(zip_bytes({"deep.stl": DEEP})),
                "reason": "layer_limit",
            }
        ]
        assert "parts/arm.rar/hand.7z/deep.zip" not in {
            entry["name"] for entry in manifest["entries"]
        }

    @pytest.mark.parametrize(
        ("layers", "opened"),
        [
            pytest.param(2, ["parts/arm.rar"], id="two"),
            pytest.param(
                4,
                [
                    "parts/arm.rar",
                    "parts/arm.rar/hand.7z",
                    "parts/arm.rar/hand.7z/deep.zip",
                ],
                id="four",
            ),
        ],
    )
    def test_opens_archives_up_to_the_configured_layer(
        self,
        tmp_path: Path,
        client: TestClient,
        auth_headers: dict[str, str],
        monkeypatch: pytest.MonkeyPatch,
        layers: int,
        opened: list[str],
    ) -> None:
        use_local_storage(tmp_path)
        monkeypatch.setitem(_overlay, "max_archive_layers", layers)

        manifest = _review(client, auth_headers, "bundle.zip", _bundle())

        assert manifest["archive_layers"] == layers
        assert [archive["path"] for archive in manifest["expanded_archives"]] == opened

    def test_skips_an_encrypted_inner_archive_with_its_reason(
        self, tmp_path: Path, client: TestClient, auth_headers: dict[str, str]
    ) -> None:
        use_local_storage(tmp_path)
        bundle = zip_bytes(
            {
                "top.stl": TOP,
                "locked.7z": seven_zip_bytes({"arm.stl": ARM}, password="secret"),
            }
        )

        manifest = _review(client, auth_headers, "bundle.zip", bundle)

        assert [
            (archive["path"], archive["reason"])
            for archive in manifest["skipped_archives"]
        ] == [("locked.7z", "encrypted")]
        assert [e["name"] for e in manifest["entries"] if e["file_type"]] == ["top.stl"]

    def test_opens_archives_inside_an_uploaded_7z(
        self, tmp_path: Path, client: TestClient, auth_headers: dict[str, str]
    ) -> None:
        use_local_storage(tmp_path)
        layer3 = tar_bytes({"hand.stl": HAND})
        layer2 = zip_bytes({"arm.stl": ARM, "hand.tar.gz": layer3})
        bundle = seven_zip_bytes({"kit.zip": layer2})

        manifest = _review(client, auth_headers, "bundle.7z", bundle)

        assert sorted(e["name"] for e in manifest["entries"] if e["file_type"]) == [
            "kit.zip/arm.stl",
            "kit.zip/hand.tar.gz/hand.stl",
        ]

    def test_refuses_an_encrypted_upload(
        self, tmp_path: Path, client: TestClient, auth_headers: dict[str, str]
    ) -> None:
        use_local_storage(tmp_path)

        job = _completed(
            client,
            client.post(
                "/api/v1/ingest/archive/inspect",
                headers=auth_headers,
                files={
                    "file": (
                        "locked.7z",
                        seven_zip_bytes({"a.stl": TOP}, password="secret"),
                        "application/x-7z-compressed",
                    )
                },
            ),
            auth_headers,
        )

        assert (job["state"], job["error"]) == ("failed", "archive_encrypted")

    def test_reviews_archives_inside_a_url_download(
        self, tmp_path: Path, client: TestClient, auth_headers: dict[str, str]
    ) -> None:
        use_local_storage(tmp_path)

        async def download(url: str, *, window, **_kwargs):
            staged = window.directory / "bundle.zip"
            staged.write_bytes(_bundle())
            window.seal(staged)
            return staged, "bundle.zip"

        with (
            patch("app.api.v1.ingest.importer.validate_public_url", return_value=None),
            patch(
                "app.api.v1.ingest.importer.download_to_staging",
                new=AsyncMock(side_effect=download),
            ),
        ):
            job = _completed(
                client,
                client.post(
                    "/api/v1/ingest/url",
                    headers=auth_headers,
                    json={"url": "https://example.com/bundle.zip"},
                ),
                auth_headers,
            )

        assert job["state"] == "completed", job
        assert [archive["path"] for archive in job["result"]["expanded_archives"]] == [
            "parts/arm.rar",
            "parts/arm.rar/hand.7z",
        ]


class TestNestedImport:
    def test_imports_models_into_collections_named_after_each_archive(
        self,
        tmp_path: Path,
        client: TestClient,
        db_session: Session,
        auth_headers: dict[str, str],
    ) -> None:
        use_local_storage(tmp_path)
        manifest = _review(client, auth_headers, "bundle.zip", _bundle())

        job = _import(
            client,
            auth_headers,
            manifest,
            ["top.stl", "parts/arm.rar/arm.stl", "parts/arm.rar/hand.7z/v2/hand.stl"],
        )

        assert job["state"] == "completed", job
        assert {
            name: _collection_of(db_session, name)
            for name in ("top.stl", "arm.stl", "hand.stl")
        } == {
            "top.stl": "bundle",
            "arm.stl": "bundle/parts/arm",
            "hand.stl": "bundle/parts/arm/hand/v2",
        }

    def test_imports_the_bytes_of_a_nested_model(
        self,
        tmp_path: Path,
        client: TestClient,
        db_session: Session,
        auth_headers: dict[str, str],
    ) -> None:
        use_local_storage(tmp_path)
        manifest = _review(client, auth_headers, "bundle.zip", _bundle())
        _import(client, auth_headers, manifest, ["parts/arm.rar/hand.7z/v2/hand.stl"])

        file = db_session.exec(
            select(File).where(File.original_filename == "hand.stl")
        ).one()
        downloaded = client.get(
            f"/api/v1/files/{file.id}/download", headers=auth_headers
        )

        assert downloaded.content == HAND

    def test_imports_only_the_selected_nested_entries(
        self,
        tmp_path: Path,
        client: TestClient,
        db_session: Session,
        auth_headers: dict[str, str],
    ) -> None:
        use_local_storage(tmp_path)
        manifest = _review(client, auth_headers, "bundle.zip", _bundle())

        _import(client, auth_headers, manifest, ["parts/arm.rar/arm.stl"])

        assert {
            file.original_filename
            for file in db_session.exec(select(File)).all()
            if file.original_filename.endswith(".stl")
        } == {"arm.stl"}

    def test_imports_a_review_recorded_before_nested_archives(
        self,
        tmp_path: Path,
        client: TestClient,
        db_session: Session,
        auth_headers: dict[str, str],
    ) -> None:
        use_local_storage(tmp_path)
        manifest = _review(client, auth_headers, "bundle.zip", _bundle())
        request = db_session.get(IngestRequest, manifest["archive_id"])
        assert request is not None and request.manifest_json is not None
        stored = json.loads(request.manifest_json)
        for field in ("archive_layers", "expanded_archives", "skipped_archives"):
            del stored[field]
        stored["entries"] = [
            entry for entry in stored["entries"] if entry["name"] == "top.stl"
        ]
        request.manifest_json = json.dumps(stored)
        db_session.add(request)
        db_session.commit()

        job = _import(client, auth_headers, manifest, ["top.stl"])

        assert job["state"] == "completed", job
        assert _collection_of(db_session, "top.stl") == "bundle"

    def test_refuses_an_import_whose_archives_changed_since_review(
        self,
        tmp_path: Path,
        client: TestClient,
        auth_headers: dict[str, str],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        use_local_storage(tmp_path)
        manifest = _review(client, auth_headers, "bundle.zip", _bundle())
        # The hand archive's two files no longer fit the shared entry limit.
        monkeypatch.setitem(_overlay, "max_archive_entries", 4)

        job = _import(client, auth_headers, manifest, ["parts/arm.rar/arm.stl"])

        assert job["error"] == "archive_review_stale"
