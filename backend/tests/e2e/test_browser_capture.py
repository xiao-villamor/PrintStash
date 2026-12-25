"""E2E: the Chrome extension's API contract persists a browser capture."""

from __future__ import annotations

import hashlib
from pathlib import Path
from urllib.parse import urlsplit

import pytest
import pytest_asyncio
from printstash_core.imports import CaptureManifestV2, ResolvedAsset
from sqlmodel import select

from app.db.models import (
    ArtifactProvenanceLink,
    BrowserDevice,
    File,
    GeometryFingerprint,
    InboxItem,
    InboxItemState,
    Model,
    User,
)
from app.db.session import SessionFactory
from app.modules.identity.auth import create_api_key
from app.modules.ingestion import import_resolvers, importer, scratch_windows
from app.modules.ingestion.inbox import resolution
from app.modules.storage.storage_backend.runtime import get_backend
from tests.e2e._jobs import settle
from tests.paths import FIXTURES_DIR, TESTDATA_DIR


def _captured_manifest() -> CaptureManifestV2:
    return CaptureManifestV2.from_dict(
        {
            "schema_version": 2,
            "kind": "model_files",
            "source": {
                "provider": "printables",
                "canonical_url": "https://www.printables.com/model/3161-3d-benchy",
                "source_item_id": "3161",
                "source_revision": None,
                "adapter_version": "fixture-v1",
                "fields": {"title": {"value": "3D Benchy", "origin": "confirmed"}},
            },
            "files": [
                {"id": "stl-1", "name": "benchy.stl", "file_type": "stl", "size": 12}
            ],
            "selected_ids": ["stl-1"],
        }
    )


def _fixture_resolved_asset(manifest: CaptureManifestV2) -> ResolvedAsset:
    return ResolvedAsset(
        manifest=manifest,
        source_selection_id="stl-1",
        source_file_id="stl-1",
        source_filename="benchy.gcode",
        download_url="https://fixture.invalid/benchy.gcode",
        source_item_id="3161",
    )


def _dominant_channel(content: bytes) -> int:
    """Index of the strongest RGB channel at the centre of an encoded image."""
    import io

    from PIL import Image

    with Image.open(io.BytesIO(content)) as image:
        rgb = image.convert("RGB")
        pixel = rgb.getpixel((rgb.width // 2, rgb.height // 2))
        return max(range(3), key=lambda channel: pixel[channel])


class TestBrowserCapture:
    """The browser extension's whole capture flow, end to end against fixtures.

    A capture starts in a page the server never sees: the extension reads the
    model page, uploads the files one at a time, and PrintStash assembles them
    into an inbox item the user reviews. Every step crosses a trust boundary — the
    payload is attacker-shaped by construction — so these run the real flow
    rather than the services under it."""

    @pytest.mark.asyncio
    async def test_five_selected_files_reach_pending_imports(
        self, api, superuser_headers
    ):
        source = b"solid five\nendsolid five\n"
        url = "https://www.printables.com/model/1234-five-files"
        captured = await api.post(
            "/api/v1/inbox/capture-upload-slots",
            headers=superuser_headers,
            json={
                "source_url": url,
                "capture_source": {
                    "provider": "printables",
                    "canonical_url": url,
                    "source_item_id": "1234",
                    "source_revision": None,
                    "adapter_version": "fixture-v1",
                    "fields": {"title": {"value": "Five files", "origin": "confirmed"}},
                    "tags": [],
                },
                "files": [
                    {
                        "id": f"file-{index}",
                        "filename": f"file-{index}.stl",
                        "media_type": "model/stl",
                        "size_bytes": len(source),
                        "sha256": hashlib.sha256(source).hexdigest(),
                    }
                    for index in range(5)
                ],
            },
        )
        assert captured.status_code == 201, captured.text
        item_id = captured.json()["item"]["id"]
        for slot in captured.json()["slots"]:
            uploaded = await api.put(
                f"/api/v1/inbox/capture-upload-slots/{slot['id']}",
                headers={**superuser_headers, "content-type": "model/stl"},
                content=source,
            )
            assert uploaded.status_code == 200, uploaded.text
        finalized = await api.post(
            f"/api/v1/inbox/{item_id}/capture-upload-finalize",
            headers=superuser_headers,
        )
        assert finalized.status_code == 200, finalized.text
        assert finalized.json()["state"] == "review"
        cancel_after_review = await api.delete(
            f"/api/v1/inbox/{item_id}/capture-upload", headers=superuser_headers
        )
        assert cancel_after_review.status_code == 409, cancel_after_review.text

    async def _import_archives(self, api, superuser_headers, archives):
        from tests.factories.capture import capture_source

        url = "https://www.printables.com/model/1234-meshes"
        captured = await api.post(
            "/api/v1/inbox/capture-upload-slots",
            headers=superuser_headers,
            json={
                "source_url": url,
                "capture_source": capture_source(
                    provider="printables",
                    canonical_url=url,
                    source_item_id="1234",
                    fields={
                        "title": {"value": "Mesh collection", "origin": "confirmed"}
                    },
                ),
                "files": [
                    {
                        "id": key,
                        "filename": f"{key}.zip",
                        "media_type": "application/octet-stream",
                        "size_bytes": len(original),
                        "sha256": hashlib.sha256(original).hexdigest(),
                    }
                    for key, original in archives.items()
                ],
            },
        )
        assert captured.status_code == 201, captured.text
        item_id = captured.json()["item"]["id"]
        for slot in captured.json()["slots"]:
            uploaded = await api.put(
                f"/api/v1/inbox/capture-upload-slots/{slot['id']}",
                headers={
                    **superuser_headers,
                    "Content-Type": "application/octet-stream",
                },
                content=archives[slot["source_file_id"]],
            )
            assert uploaded.status_code == 200, uploaded.text
        finalized = await api.post(
            f"/api/v1/inbox/{item_id}/capture-upload-finalize",
            headers=superuser_headers,
        )
        assert finalized.status_code == 200, finalized.text
        imported = await api.post(
            f"/api/v1/inbox/{item_id}/import",
            headers=superuser_headers,
            json={"selected_ids": list(archives)},
        )
        assert imported.status_code == 200, imported.text
        settle()
        item = (
            await api.get(f"/api/v1/inbox/{item_id}", headers=superuser_headers)
        ).json()
        assert item["state"] == "completed", item
        return item

    @pytest.mark.asyncio
    async def test_printables_zip_selection_is_independent(
        self, api, superuser_headers, e2e_db
    ):
        from tests.factories.content import zip_bytes

        archives = {
            "boat": zip_bytes(
                {"3dbenchy.stl": (TESTDATA_DIR / "benchy/3dbenchy.stl").read_bytes()}
            ),
            "cube": zip_bytes(
                {
                    "Calibration Cube.stl": (
                        TESTDATA_DIR / "Calibration Cube.stl"
                    ).read_bytes()
                }
            ),
        }
        item = await self._import_archives(api, superuser_headers, archives)
        assert len({r["model_id"] for r in item["results"]}) == 2

    @pytest.mark.asyncio
    async def test_printables_zip_keeps_meshes_on_one_model(
        self, api, superuser_headers, e2e_db
    ):
        from tests.factories.content import zip_bytes

        meshes = {
            "3dbenchy.stl": (TESTDATA_DIR / "benchy/3dbenchy.stl").read_bytes(),
            "Calibration Cube.stl": (
                TESTDATA_DIR / "Calibration Cube.stl"
            ).read_bytes(),
        }
        item = await self._import_archives(
            api, superuser_headers, {"parts": zip_bytes(meshes)}
        )
        results = item["results"]
        assert len(results) == 2
        assert {r["model_id"] for r in results} == {item["resulting_model_id"]}
        assert len({r["file_id"] for r in results}) == 2
        assert {r["original_filename"] for r in results} == set(meshes)
        detail = await api.get(
            f"/api/v1/models/{item['resulting_model_id']}", headers=superuser_headers
        )
        assert detail.json()["name"] == "Mesh collection"
        assert {f["id"] for f in detail.json()["files"]} == {
            r["file_id"] for r in results
        }
        for result in results:
            download = await api.get(
                f"/api/v1/files/{result['file_id']}/download", headers=superuser_headers
            )
            assert download.content == meshes[result["original_filename"]]

    @pytest.mark.asyncio
    async def test_preserves_capture_artifact_content(
        self, api, superuser_headers, e2e_db
    ):
        source = (TESTDATA_DIR / "Spatula_Printables_IS.3mf").read_bytes()
        url = "https://www.printables.com/model/1234-test-spatula"
        configured = await api.patch(
            "/api/v1/similarity/settings",
            headers=superuser_headers,
            json={"enabled": True},
        )
        assert configured.status_code == 200, configured.text

        captured = await api.post(
            "/api/v1/inbox/capture-upload-slots",
            headers=superuser_headers,
            json={
                "source_url": url,
                "capture_source": {
                    "provider": "printables",
                    "canonical_url": url,
                    "source_item_id": "1234",
                    "source_revision": None,
                    "adapter_version": "fixture-v1",
                    "fields": {"title": {"value": "Spatula", "origin": "confirmed"}},
                    "tags": [],
                },
                "files": [
                    {
                        "id": "spatula",
                        "filename": "spatula.3mf",
                        "media_type": "application/octet-stream",
                        "size_bytes": len(source),
                        "sha256": hashlib.sha256(source).hexdigest(),
                    }
                ],
            },
        )
        assert captured.status_code == 201, captured.text
        item_id = captured.json()["item"]["id"]
        slot_id = captured.json()["slots"][0]["id"]
        uploaded = await api.put(
            f"/api/v1/inbox/capture-upload-slots/{slot_id}",
            headers={**superuser_headers, "content-type": "application/octet-stream"},
            content=source,
        )
        assert uploaded.status_code == 200, uploaded.text
        finalized = await api.post(
            f"/api/v1/inbox/{item_id}/capture-upload-finalize",
            headers=superuser_headers,
        )
        assert finalized.status_code == 200, finalized.text
        imported = await api.post(
            f"/api/v1/inbox/{item_id}/import",
            headers=superuser_headers,
            json={"selected_ids": ["spatula"]},
        )
        assert imported.status_code == 200, imported.text
        settle()

        completed = await api.get(f"/api/v1/inbox/{item_id}", headers=superuser_headers)
        assert completed.json()["state"] == "completed", completed.text
        file_id = completed.json()["results"][0]["file_id"]
        file = e2e_db.get(File, file_id)
        fingerprint = e2e_db.exec(
            select(GeometryFingerprint).where(
                GeometryFingerprint.file_id == file_id,
                GeometryFingerprint.component_index == 0,
            )
        ).one()
        assert fingerprint.state == "ready"
        assert get_backend().read_bytes(file.path) == source
        provenance = await api.get(
            f"/api/v1/models/{file.model_id}/provenance", headers=superuser_headers
        )
        assert provenance.json()["sources"][0]["canonical_url"] == url

    @pytest.mark.asyncio
    async def test_browser_capture_resolves_offline_printables_fixture_to_review(
        self, api, superuser_headers, e2e_db, monkeypatch
    ) -> None:
        """The public capture endpoint persists V2 review data without egress."""
        owner = e2e_db.exec(select(User).where(User.username == "e2e-admin")).one()
        monkeypatch.setattr(importer, "validate_public_url", lambda _url: None)

        async def _fixture_capture(_url: str) -> CaptureManifestV2:
            return _captured_manifest()

        monkeypatch.setattr(
            import_resolvers, "resolve_capture_manifest", _fixture_capture
        )
        captured = await api.post(
            "/api/v1/inbox",
            headers=superuser_headers,
            json={"url": "https://www.printables.com/model/3161-3d-benchy"},
        )

        assert captured.status_code == 202, captured.text
        settle()
        detail = await api.get(
            f"/api/v1/inbox/{captured.json()['id']}", headers=superuser_headers
        )
        assert detail.status_code == 200, detail.text
        assert detail.json()["state"] == "review"
        assert detail.json()["manifest"] == _captured_manifest().to_dict()
        assert e2e_db.exec(select(InboxItem)).one().owner_user_id == owner.id

    @pytest.mark.asyncio
    async def test_offline_capture_import_recapture_deduplicates_durable_artifact(
        self, api, superuser_headers, e2e_db, monkeypatch
    ) -> None:
        """Offline URL capture follows the real Inbox/import/provenance transaction."""
        manifest = _captured_manifest()
        manifest = CaptureManifestV2.from_dict(
            {
                **manifest.to_dict(),
                "files": [
                    {
                        "id": "stl-1",
                        "name": "benchy.gcode",
                        "file_type": "gcode",
                        "size": (FIXTURES_DIR / "sample.gcode").stat().st_size,
                    }
                ],
            }
        )
        monkeypatch.setattr(importer, "validate_public_url", lambda _url: None)

        async def _fixture_capture(_url: str) -> CaptureManifestV2:
            return manifest

        # `context` is required, not defaulted: it carries the owner the resolution
        # runs as, and a stand-in that quietly tolerated its absence is what let this
        # signature drift out of step with production in the first place.
        async def _fixture_resolved(
            _url: str,
            _manifest: CaptureManifestV2,
            _ids: list[str],
            context: import_resolvers.ProviderResolutionContext,
        ):
            assert context.owner_user_id is not None
            return [_fixture_resolved_asset(manifest)]

        async def _fixture_download(
            url: str,
            *,
            window_max_bytes: int,
            window: scratch_windows.ScratchWindow,
        ):
            assert url == "https://fixture.invalid/benchy.gcode"
            data = (FIXTURES_DIR / "sample.gcode").read_bytes()
            assert len(data) <= min(window_max_bytes, window.max_bytes)
            target = window.directory / "benchy.gcode"
            target.write_bytes(data)
            window.seal(target)
            return target, "benchy.gcode"

        monkeypatch.setattr(
            import_resolvers, "resolve_capture_manifest", _fixture_capture
        )
        monkeypatch.setattr(
            import_resolvers, "resolve_selected_assets", _fixture_resolved
        )
        monkeypatch.setattr(importer, "download_to_staging", _fixture_download)

        async def capture_and_import() -> dict:
            captured = await api.post(
                "/api/v1/inbox",
                headers=superuser_headers,
                json={"url": "https://www.printables.com/model/3161-3d-benchy"},
            )
            assert captured.status_code == 202, captured.text
            item_id = captured.json()["id"]
            settle()
            imported = await api.post(
                f"/api/v1/inbox/{item_id}/import",
                headers=superuser_headers,
                json={"selected_ids": ["stl-1"]},
            )
            assert imported.status_code == 200, imported.text
            settle()
            return (
                await api.get(f"/api/v1/inbox/{item_id}", headers=superuser_headers)
            ).json()

        first = await capture_and_import()
        assert first["state"] == "completed", first.get("error_code")
        assert first["results"][0]["state"] == "imported"
        assert len(e2e_db.exec(select(File)).all()) == 1
        assert len(e2e_db.exec(select(ArtifactProvenanceLink)).all()) == 1
        assert len(e2e_db.exec(select(Model)).all()) == 1

        model_id = first["results"][0]["model_id"]
        source = (
            await api.get(
                f"/api/v1/models/{model_id}/provenance", headers=superuser_headers
            )
        ).json()["sources"][0]
        overridden = await api.patch(
            f"/api/v1/models/{model_id}/provenance/{source['id']}",
            headers=superuser_headers,
            json={"overrides": {"title": "My Benchy"}},
        )
        assert overridden.status_code == 200, overridden.text
        title = overridden.json()["sources"][0]["fields"][0]
        assert title["effective_value"] == "My Benchy"
        assert title["effective_origin"] == "user"

        second = await capture_and_import()
        assert second["state"] == "completed"
        assert second["results"][0]["state"] == "deduplicated"
        assert len(e2e_db.exec(select(File)).all()) == 1
        preserved = await api.get(
            f"/api/v1/models/{model_id}/provenance", headers=superuser_headers
        )
        assert (
            preserved.json()["sources"][0]["fields"][0]["effective_value"]
            == "My Benchy"
        )

    @pytest.mark.asyncio
    async def test_offline_capture_partial_result_retries_only_failed_selection(
        self, api, superuser_headers, e2e_db, monkeypatch
    ) -> None:
        """One child can fail while its sibling remains durable and is not retried."""
        manifest = CaptureManifestV2.from_dict(
            {
                **_captured_manifest().to_dict(),
                "files": [
                    {
                        "id": "good",
                        "name": "good.gcode",
                        "file_type": "gcode",
                        "size": (FIXTURES_DIR / "sample.gcode").stat().st_size,
                    },
                    {
                        "id": "bad",
                        "name": "bad.gcode",
                        "file_type": "gcode",
                        "size": (FIXTURES_DIR / "sample.gcode").stat().st_size
                        + len(b"\n; bad fixture\n"),
                    },
                ],
                "selected_ids": ["good", "bad"],
            }
        )
        monkeypatch.setattr(importer, "validate_public_url", lambda _url: None)
        resolution_calls: list[list[str]] = []

        async def _fixture_capture(_url: str) -> CaptureManifestV2:
            return manifest

        async def _fixture_resolved(
            _url: str,
            _manifest: CaptureManifestV2,
            selected_ids: list[str],
            context: import_resolvers.ProviderResolutionContext,
        ) -> list[ResolvedAsset]:
            assert context.owner_user_id is not None
            resolution_calls.append(selected_ids)
            return [
                ResolvedAsset(
                    manifest=manifest,
                    source_selection_id=file_id,
                    source_file_id=file_id,
                    source_filename=f"{file_id}.gcode",
                    download_url=f"https://fixture.invalid/{file_id}.gcode",
                    source_item_id="3161",
                )
                for file_id in selected_ids
            ]

        async def _fixture_download(
            url: str,
            *,
            window_max_bytes: int,
            window: scratch_windows.ScratchWindow,
        ):
            file_id = Path(urlsplit(url).path).stem
            data = (FIXTURES_DIR / "sample.gcode").read_bytes()
            if file_id == "bad":
                data += b"\n; bad fixture\n"
            assert len(data) <= min(window_max_bytes, window.max_bytes)
            staged_path = window.directory / f"{file_id}.gcode"
            staged_path.write_bytes(data)
            window.seal(staged_path)
            return staged_path, f"{file_id}.gcode"

        original_commit = importer.commit_staged_artifact
        fail_bad = True

        def _one_bad_file(staged, **kwargs):
            nonlocal fail_bad
            if staged.original_filename == "bad.gcode" and fail_bad:
                fail_bad = False
                raise RuntimeError("fixture_child_failure")
            return original_commit(staged, **kwargs)

        monkeypatch.setattr(
            import_resolvers, "resolve_capture_manifest", _fixture_capture
        )
        monkeypatch.setattr(
            import_resolvers, "resolve_selected_assets", _fixture_resolved
        )
        monkeypatch.setattr(importer, "download_to_staging", _fixture_download)
        monkeypatch.setattr(importer, "commit_staged_artifact", _one_bad_file)

        captured = await api.post(
            "/api/v1/inbox",
            headers=superuser_headers,
            json={"url": "https://www.printables.com/model/3161-3d-benchy"},
        )
        item_id = captured.json()["id"]
        settle()
        first = await api.post(
            f"/api/v1/inbox/{item_id}/import",
            headers=superuser_headers,
            json={"selected_ids": ["good", "bad"]},
        )
        assert first.status_code == 200, first.text
        settle()
        partial = (
            await api.get(f"/api/v1/inbox/{item_id}", headers=superuser_headers)
        ).json()
        assert partial["state"] == "completed"
        assert partial["completion"] == "partial"
        assert {result["state"] for result in partial["results"]} == {
            "imported",
            "failed",
        }
        assert len(e2e_db.exec(select(File)).all()) == 1

        retried = await api.post(
            f"/api/v1/inbox/{item_id}/retry", headers=superuser_headers
        )
        assert retried.status_code == 200, retried.text
        assert retried.json()["manifest"]["selected_ids"] == ["bad"]
        settle()
        assert resolution_calls == [["good", "bad"], ["bad"]]
        completed = (
            await api.get(f"/api/v1/inbox/{item_id}", headers=superuser_headers)
        ).json()
        assert completed["state"] == "completed"
        assert completed["completion"] == "complete"
        assert {result["state"] for result in completed["results"]} == {"imported"}
        assert len(e2e_db.exec(select(File)).all()) == 2

    @pytest.mark.asyncio
    async def test_named_api_key_verifies_browser_extension_connection(
        self, api, superuser_headers, e2e_db
    ) -> None:
        del superuser_headers
        owner = e2e_db.exec(select(User).where(User.username == "e2e-admin")).one()
        _record, raw_key = create_api_key(e2e_db, owner.id, "Browser connection")

        health = await api.get("/api/v1/health")
        assert health.status_code == 200
        assert health.json() == {
            "status": "ok",
            "capture_import_intent": True,
            "name": "PrintStash",
            "storage": {
                "provider": "local",
                "capabilities": {
                    "conditional_create": True,
                    "object_identity": "inode",
                    "verified_delete": True,
                    "conditional_replace": True,
                    "namespace_ownership": True,
                    "direct_path": True,
                    "browser_multipart_upload": False,
                    "multipart_sha256_checksums": False,
                    "server_side_copy": False,
                    "tier": "verified",
                    "warnings": [],
                },
                "tier": "verified",
                "diagnostics": {"probed": False},
                "warnings": [],
            },
        }

        login = await api.post(
            "/api/v1/auth/login",
            json={"username": owner.username, "api_key": raw_key, "remember_me": False},
        )
        assert login.status_code == 200, login.text
        profile = await api.get(
            "/api/v1/auth/me",
            headers={"Authorization": f"Bearer {login.json()['access_token']}"},
        )
        assert profile.status_code == 200, profile.text
        assert profile.json()["username"] == owner.username
        assert profile.json()["is_superuser"] is True

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("page_url", "title"),
        [
            ("https://www.printables.com/model/3161-3d-benchy/files", "3DBenchy"),
            ("https://www.thingiverse.com/thing:763622/files", "Whistle"),
            ("https://cdn.example.com/models/calibration-cube.stl", "Calibration cube"),
        ],
    )
    async def test_named_api_key_captures_supported_browser_source_for_pending_imports(
        self, api, superuser_headers, e2e_db, monkeypatch, page_url: str, title: str
    ) -> None:
        del superuser_headers  # seeds the same account the extension logs in as
        owner = e2e_db.exec(select(User).where(User.username == "e2e-admin")).one()
        _record, raw_key = create_api_key(e2e_db, owner.id, "Chrome importer")

        # Capture durability is the extension boundary. Source resolution has its
        # own real-egress E2E coverage and is deliberately deferred here.
        monkeypatch.setattr(importer, "validate_public_url", lambda _url: None)

        async def _defer_resolution(
            _item_id: int,
            *,
            owner: scratch_windows.JobWindowOwner,
            session_factory: SessionFactory,
        ) -> None:
            assert owner.job_id and owner.execution_epoch
            with session_factory.scoped_session() as session:
                row = session.get(InboxItem, _item_id)
                assert row is not None and row.job_id == owner.job_id

        monkeypatch.setattr(resolution, "resolve", _defer_resolution)

        login = await api.post(
            "/api/v1/auth/login",
            json={"username": owner.username, "api_key": raw_key, "remember_me": False},
        )
        assert login.status_code == 200, login.text
        headers = {"Authorization": f"Bearer {login.json()['access_token']}"}
        captured = await api.post(
            "/api/v1/inbox",
            headers=headers,
            json={
                "url": page_url,
                "title": title,
                "source_kind": "browser",
            },
        )

        assert captured.status_code == 202, captured.text
        assert captured.json()["source_kind"] == "browser"
        listed = (await api.get("/api/v1/inbox", headers=headers)).json()
        assert [(row["source_url"], row["display_title"]) for row in listed] == [
            (page_url, title)
        ]
        assert e2e_db.exec(select(InboxItem)).one().owner_user_id == owner.id

    @pytest.mark.asyncio
    async def test_named_api_key_stages_makerworld_package_from_browser(
        self, api, superuser_headers, e2e_db
    ) -> None:
        del superuser_headers
        owner = e2e_db.exec(select(User).where(User.username == "e2e-admin")).one()
        _record, raw_key = create_api_key(
            e2e_db, owner.id, "Chrome MakerWorld importer"
        )
        login = await api.post(
            "/api/v1/auth/login",
            json={"username": owner.username, "api_key": raw_key, "remember_me": False},
        )
        headers = {"Authorization": f"Bearer {login.json()['access_token']}"}
        page_url = "https://makerworld.com/en/models/1234-widget"

        captured = await api.post(
            "/api/v1/inbox/browser-upload",
            headers=headers,
            data={"source_url": page_url, "title": "Widget"},
            files={
                "file": (
                    "widget.3mf",
                    b"browser-owned-package",
                    "application/octet-stream",
                )
            },
        )

        assert captured.status_code == 201, captured.text
        body = captured.json()
        assert body["state"] == "review"
        assert body["source_kind"] == "browser"
        assert body["source_url"] == page_url
        assert body["manifest"] == {
            "kind": "browser_file",
            "title": "widget.3mf",
            "filename": "widget.3mf",
            "size": len(b"browser-owned-package"),
        }
        e2e_db.expire_all()
        row = e2e_db.exec(select(InboxItem)).one()
        assert row.state == InboxItemState.REVIEW
        assert row.staging_key is not None
        staged = Path(row.staging_key)
        assert staged.read_bytes() == b"browser-owned-package"

    @pytest.mark.asyncio
    async def test_browser_upload_rejects_non_makerworld_source(
        self, api, superuser_headers, e2e_db
    ) -> None:
        del superuser_headers
        owner = e2e_db.exec(select(User).where(User.username == "e2e-admin")).one()
        _record, raw_key = create_api_key(e2e_db, owner.id, "Chrome source check")
        login = await api.post(
            "/api/v1/auth/login",
            json={"username": owner.username, "api_key": raw_key, "remember_me": False},
        )
        headers = {"Authorization": f"Bearer {login.json()['access_token']}"}

        captured = await api.post(
            "/api/v1/inbox/browser-upload",
            headers=headers,
            data={"source_url": "https://www.printables.com/model/3161-benchy"},
            files={"file": ("benchy.3mf", b"not-staged", "application/octet-stream")},
        )

        assert captured.status_code == 400
        assert captured.json()["detail"] == "makerworld_model_page_required"
        assert e2e_db.exec(select(InboxItem)).all() == []


class TestGroupedCapture:
    """The extension's checkboxes: one publication, one Multipart Model."""

    @staticmethod
    async def _import(
        api, headers: dict[str, str], meshes: dict[str, bytes], **payload
    ) -> dict:
        """Send the files as the extension does and return the set they made."""
        from tests.factories.capture import DEFAULT_SOURCE_URL, capture_source

        started = await api.post(
            "/api/v1/inbox/capture-sessions",
            headers=headers,
            json={
                "request_key": "grouped-e2e",
                "source_url": DEFAULT_SOURCE_URL,
                "capture_source": capture_source(),
                "on_ready": "import",
                "files": [
                    {"id": name, "name": name, "file_type": "stl"} for name in meshes
                ],
                **payload,
            },
        )
        assert started.status_code == 201, started.text
        item_id = started.json()["item"]["id"]
        for name, body in meshes.items():
            declared = await api.post(
                f"/api/v1/inbox/{item_id}/capture-files",
                headers=headers,
                json={
                    "id": name,
                    "filename": name,
                    "media_type": "model/stl",
                    "size_bytes": len(body),
                    "sha256": hashlib.sha256(body).hexdigest(),
                },
            )
            assert declared.status_code == 201, declared.text
            uploaded = await api.put(
                f"/api/v1/inbox/capture-upload-slots/{declared.json()['id']}",
                headers={**headers, "Content-Type": "model/stl"},
                content=body,
            )
            assert uploaded.status_code == 200, uploaded.text
        finalized = await api.post(
            f"/api/v1/inbox/{item_id}/capture-upload-finalize", headers=headers
        )
        assert finalized.status_code == 200, finalized.text
        settle()

        status = (
            await api.get(f"/api/v1/inbox/{item_id}/capture-status", headers=headers)
        ).json()
        assert (status["state"], status["completion"]) == ("completed", "complete")
        made = await api.get(
            f"/api/v1/multipart-models/{status['resulting_multipart_model_id']}",
            headers=headers,
        )
        assert made.status_code == 200, made.text
        return made.json()

    @pytest.mark.asyncio
    async def test_imports_a_publication_as_one_multipart_model(
        self, api, superuser_headers, e2e_db
    ):
        capabilities = await api.get(
            "/api/v1/inbox/capture-capabilities", headers=superuser_headers
        )
        assert capabilities.json()["grouping"] is True
        meshes = {
            "boat_hull.stl": (TESTDATA_DIR / "benchy/3dbenchy.stl").read_bytes(),
            "display_cube.stl": (TESTDATA_DIR / "Calibration Cube.stl").read_bytes(),
        }

        made = await self._import(
            api,
            superuser_headers,
            meshes,
            title="Boat on a cube",
            grouping="multipart",
        )

        assert (made["name"], [part["name"] for part in made["parts"]]) == (
            "Boat on a cube",
            ["boat hull", "display cube"],
        )
        for part, body in zip(made["parts"], meshes.values(), strict=True):
            model = await api.get(
                f"/api/v1/models/{part['models'][0]['id']}", headers=superuser_headers
            )
            file_id = model.json()["files"][0]["id"]
            download = await api.get(
                f"/api/v1/files/{file_id}/download", headers=superuser_headers
            )
            assert download.content == body

    @pytest.mark.parametrize(
        ("grouping", "parts"),
        [
            ("multipart", {"Clicker toy": 2}),
            ("parts", {"Keycaps": 1, "Clicker base": 1}),
        ],
        ids=["alternatives", "different-pieces"],
    )
    @pytest.mark.asyncio
    async def test_imports_print_profiles_as_the_user_describes_them(
        self, api, superuser_headers, e2e_db, grouping: str, parts: dict[str, int]
    ):
        meshes = {
            "Keycaps.stl": (TESTDATA_DIR / "Calibration Cube.stl").read_bytes(),
            "Clicker base.stl": (TESTDATA_DIR / "benchy/3dbenchy.stl").read_bytes(),
        }

        made = await self._import(
            api,
            superuser_headers,
            meshes,
            title="Clicker toy",
            grouping=grouping,
            schema_version=3,
            profiles={
                name: {"id": name, "name": name, "origin": "provider"}
                for name in meshes
            },
        )

        assert {part["name"]: len(part["models"]) for part in made["parts"]} == parts


class TestBrowserGalleryCapture:
    @pytest.mark.asyncio
    async def test_imports_a_recoverable_publication_gallery(
        self, api, superuser_headers, e2e_db
    ):
        import io

        from PIL import Image

        from tests.factories.capture import DEFAULT_SOURCE_URL, capture_source

        original = (FIXTURES_DIR / "sample.gcode").read_bytes()
        source = capture_source()
        captured = await api.post(
            "/api/v1/inbox/capture-sessions",
            headers=superuser_headers,
            json={
                "request_key": "gallery-e2e",
                "source_url": DEFAULT_SOURCE_URL,
                "capture_source": source,
                "files": [{"id": "part", "name": "part.gcode", "file_type": "gcode"}],
                "gallery": [
                    {"id": str(i) * 64, "name": f"photo-{i}.png"} for i in range(3)
                ],
            },
        )
        assert captured.status_code == 201, captured.text
        item_id = captured.json()["item"]["id"]
        declaration = await api.post(
            f"/api/v1/inbox/{item_id}/capture-files",
            headers=superuser_headers,
            json={
                "id": "part",
                "filename": "part.gcode",
                "media_type": "application/octet-stream",
                "size_bytes": len(original),
                "sha256": hashlib.sha256(original).hexdigest(),
            },
        )
        assert declaration.status_code == 201, declaration.text
        uploaded = await api.put(
            f"/api/v1/inbox/capture-upload-slots/{declaration.json()['id']}",
            headers={**superuser_headers, "Content-Type": "application/octet-stream"},
            content=original,
        )
        assert uploaded.status_code == 200, uploaded.text
        expected = []
        for i, color in enumerate(("red", "green", "blue")):
            buffer = io.BytesIO()
            Image.new("RGB", (16, 16), color).save(buffer, "PNG")
            data = buffer.getvalue()
            expected.append(i)
            declared = await api.post(
                f"/api/v1/inbox/{item_id}/capture-images/{i}",
                headers=superuser_headers,
                json={
                    "id": str(i) * 64,
                    "filename": f"photo-{i}.png",
                    "media_type": "image/png",
                    "size_bytes": len(data),
                    "sha256": hashlib.sha256(data).hexdigest(),
                },
            )
            assert declared.status_code == 201, declared.text
            uploaded = await api.put(
                f"/api/v1/inbox/capture-upload-slots/{declared.json()['id']}",
                headers={**superuser_headers, "Content-Type": "image/png"},
                content=data,
            )
            assert uploaded.status_code == 200, uploaded.text
        finalized = await api.post(
            f"/api/v1/inbox/{item_id}/capture-upload-finalize",
            headers=superuser_headers,
        )
        assert finalized.status_code == 200, finalized.text
        imported = await api.post(
            f"/api/v1/inbox/{item_id}/import",
            headers=superuser_headers,
            json={"selected_ids": ["part"]},
        )
        assert imported.status_code == 200, imported.text
        settle()
        item = (
            await api.get(f"/api/v1/inbox/{item_id}", headers=superuser_headers)
        ).json()
        assert item["state"] == "completed", item
        result = item["results"][0]
        artifact = await api.get(
            f"/api/v1/files/{result['file_id']}/download", headers=superuser_headers
        )
        assert artifact.content == original
        detail = await api.get(
            f"/api/v1/models/{result['model_id']}", headers=superuser_headers
        )
        images = detail.json()["previews"]["source_images"]
        assert [image["position"] for image in images] == [0, 1, 2]
        # Served gallery images are re-encoded photos; their pixels identify them.
        for image, channel in zip(images, expected, strict=True):
            response = await api.get(image["url"], headers=superuser_headers)
            assert response.status_code == 200
            assert _dominant_channel(response.content) == channel
        chosen = await api.post(
            f"/api/v1/models/{result['model_id']}/cover/source",
            headers={**superuser_headers, "If-Match": detail.headers["etag"]},
            json={"source_id": images[1]["source_id"], "position": 1},
        )
        assert chosen.status_code == 200, chosen.text
        chosen_image = await api.get(
            chosen.json()["thumbnail_url"], headers=superuser_headers
        )
        assert _dominant_channel(chosen_image.content) == expected[1]


class TestCaptureOnStorageWithoutFileIdentity:
    """#681: a FUSE, virtiofs or network data volume cannot prove file identity."""

    @pytest.mark.asyncio
    async def test_reviewed_capture_can_be_deleted_with_its_files(
        self, api, superuser_headers, e2e_db, monkeypatch
    ):
        from app.db.models import CaptureUploadSlot, StorageDeleteIntent
        from app.modules.storage.storage_backend import probes
        from app.modules.storage.storage_backend.contracts import ObjectIdentity
        from app.modules.storage.storage_deletion import (
            process_storage_delete_intents,
        )
        from tests.factories.capture import DEFAULT_SOURCE_URL, capture_source

        monkeypatch.setattr(probes, "detect_fs_kind", lambda _root: "unknown")
        backend = get_backend()
        backend.ensure_setup()
        assert backend.capabilities.object_identity is ObjectIdentity.NONE
        package = (FIXTURES_DIR / "sample.gcode").read_bytes()

        captured = await api.post(
            "/api/v1/inbox/capture-sessions",
            headers=superuser_headers,
            json={
                "request_key": "no-file-identity",
                "source_url": DEFAULT_SOURCE_URL,
                "capture_source": capture_source(),
                "files": [{"id": "part", "name": "part.gcode", "file_type": "gcode"}],
            },
        )
        assert captured.status_code == 201, captured.text
        item_id = captured.json()["item"]["id"]
        declared = await api.post(
            f"/api/v1/inbox/{item_id}/capture-files",
            headers=superuser_headers,
            json={
                "id": "part",
                "filename": "part.gcode",
                "media_type": "application/octet-stream",
                "size_bytes": len(package),
                "sha256": hashlib.sha256(package).hexdigest(),
            },
        )
        assert declared.status_code == 201, declared.text
        uploaded = await api.put(
            f"/api/v1/inbox/capture-upload-slots/{declared.json()['id']}",
            headers={**superuser_headers, "Content-Type": "application/octet-stream"},
            content=package,
        )
        assert uploaded.status_code == 200, uploaded.text
        finalized = await api.post(
            f"/api/v1/inbox/{item_id}/capture-upload-finalize",
            headers=superuser_headers,
        )
        assert finalized.status_code == 200, finalized.text
        assert finalized.json()["state"] == "review"
        slot = e2e_db.get(CaptureUploadSlot, declared.json()["id"])
        assert slot is not None and slot.storage_key is not None
        storage_key = slot.storage_key
        stored = Path(storage_key)
        assert stored.read_bytes() == package

        deleted = await api.delete(
            f"/api/v1/inbox/{item_id}", headers=superuser_headers
        )

        assert deleted.status_code == 204, deleted.text
        listed = await api.get("/api/v1/inbox", headers=superuser_headers)
        assert item_id not in {item["id"] for item in listed.json()}
        process_storage_delete_intents()
        assert not stored.exists()
        e2e_db.expire_all()
        [intent] = e2e_db.exec(
            select(StorageDeleteIntent).where(StorageDeleteIntent.key == storage_key)
        ).all()
        assert (intent.authorization_mode, intent.status) == ("guarded", "completed")


class TestPairedBrowserUpload:
    """The extension's own credential, which has a use time to record.

    A signed-in session writes nothing while it authenticates. A paired browser
    does, and SQLite lets one connection write at a time: a use time left
    uncommitted locks out the staging reservation the same request makes next.
    """

    @pytest_asyncio.fixture
    async def paired_headers(self, api, superuser_headers) -> dict[str, str]:
        started = await api.post("/api/v1/browser-pairings", headers=superuser_headers)
        claimed = await api.post(
            "/api/v1/browser-pairings/claim",
            json={"code": started.json()["code"], "name": "Workshop browser"},
        )
        assert claimed.status_code == 200, claimed.text
        return {"Authorization": f"Bearer {claimed.json()['credential']}"}

    async def _upload(self, api, headers: dict[str, str]):
        return await api.post(
            "/api/v1/inbox/browser-upload",
            headers=headers,
            data={"source_url": "https://makerworld.com/en/models/1234-widget"},
            files={"file": ("widget.3mf", b"paired-package", "model/3mf")},
        )

    @pytest.mark.asyncio
    async def test_paired_browser_sends_a_file_for_review(
        self, api, paired_headers, e2e_db
    ) -> None:
        sent = await self._upload(api, paired_headers)

        assert sent.status_code == 201, sent.text
        assert sent.json()["state"] == "review"
        row = e2e_db.exec(select(InboxItem)).one()
        assert row.staging_key is not None
        assert Path(row.staging_key).read_bytes() == b"paired-package"

    @pytest.mark.asyncio
    async def test_upload_records_when_the_paired_browser_was_used(
        self, api, paired_headers, e2e_db
    ) -> None:
        assert e2e_db.exec(select(BrowserDevice)).one().last_used_at is None

        await self._upload(api, paired_headers)

        e2e_db.expire_all()
        assert e2e_db.exec(select(BrowserDevice)).one().last_used_at is not None

    @pytest.mark.asyncio
    async def test_refuses_a_file_from_a_revoked_browser(
        self, api, paired_headers, superuser_headers, e2e_db
    ) -> None:
        device_id = e2e_db.exec(select(BrowserDevice)).one().id
        revoked = await api.delete(
            f"/api/v1/browser-pairings/{device_id}", headers=superuser_headers
        )
        assert revoked.status_code == 204, revoked.text

        sent = await self._upload(api, paired_headers)

        assert (sent.status_code, sent.json()["detail"]) == (
            401,
            "invalid_browser_credential",
        )
        assert e2e_db.exec(select(InboxItem)).all() == []

    @pytest.fixture
    def declared_file(self) -> bytes:
        return b"solid paired\nendsolid paired\n"

    @pytest_asyncio.fixture
    async def paired_slot(self, api, paired_headers, declared_file: bytes) -> str:
        """The route of an upload slot the paired browser reserved."""
        from tests.factories.capture import capture_source

        url = "https://www.printables.com/model/1234-paired"
        captured = await api.post(
            "/api/v1/inbox/capture-upload-slots",
            headers=paired_headers,
            json={
                "source_url": url,
                "capture_source": capture_source(
                    provider="printables", canonical_url=url, source_item_id="1234"
                ),
                "files": [
                    {
                        "id": "file-0",
                        "filename": "paired.stl",
                        "media_type": "model/stl",
                        "size_bytes": len(declared_file),
                        "sha256": hashlib.sha256(declared_file).hexdigest(),
                    }
                ],
            },
        )
        assert captured.status_code == 201, captured.text
        slot_id = captured.json()["slots"][0]["id"]
        return f"/api/v1/inbox/capture-upload-slots/{slot_id}"

    @pytest.mark.asyncio
    async def test_paired_browser_fills_a_slot_in_one_request(
        self, api, paired_headers, paired_slot: str, declared_file: bytes
    ) -> None:
        sent = await api.put(
            paired_slot,
            headers={**paired_headers, "content-type": "model/stl"},
            content=declared_file,
        )

        assert (sent.status_code, sent.json()["state"]) == (200, "uploaded")

    @pytest.mark.asyncio
    async def test_paired_browser_fills_a_slot_in_parts(
        self, api, paired_headers, paired_slot: str, declared_file: bytes
    ) -> None:
        for offset, part in ((0, declared_file[:10]), (10, declared_file[10:])):
            stored = await api.put(
                f"{paired_slot}/parts/{offset}", headers=paired_headers, content=part
            )
            assert stored.status_code == 200, stored.text

        sent = await api.post(f"{paired_slot}/complete", headers=paired_headers)

        assert (sent.status_code, sent.json()["state"]) == (200, "uploaded")
