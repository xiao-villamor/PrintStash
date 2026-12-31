"""Archive files a Library source lists are browsed by folder and downloaded.

A folder's archives follow its collection's access, as its Models do: a
viewer of the collection sees and downloads them, and archives at the library
root are visible to administrators only. Only sources that list archives (and
are enabled) contribute any. A download streams the source's current bytes
and refuses an archive that is gone or no longer matches the last scan,
rather than serving something else under its name.
"""

from __future__ import annotations

import os
from contextlib import contextmanager
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session, select

from app.db.models import (
    Collection,
    ExternalLibrary,
    ExternalLibraryArchiveMode,
    LibrarySourceKind,
)
from app.db.session import get_session_factory
from app.modules.sources import external_library, source_archives
from app.modules.sources.library_source import LibrarySourceError, SourceContent
from tests._env import use_local_storage
from tests.integration.modules.sources.external_library._helpers import (
    enable_feature,
)

LIST = ExternalLibraryArchiveMode.LIST


@pytest.fixture
def nas(tmp_path: Path, db_session: Session) -> Path:
    use_local_storage(tmp_path)
    enable_feature(db_session)
    root = tmp_path / "nas"
    root.mkdir()
    return root


@pytest.fixture
def listing(make_external_library, tmp_path: Path):
    """A source that lists archives, for rows built without a scan."""
    return make_external_library(tmp_path, archive_mode=LIST)


def _scanned(make_external_library, nas: Path, relative: str, data: bytes) -> int:
    """Put an archive on the source, scan it, and return its listed id."""
    target = nas / relative
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(data)
    library = make_external_library(nas, archive_mode=LIST)
    external_library.scan_library(library.id)
    return library.id


def _archive_id(client: TestClient, headers: dict, collection_id: int | None) -> int:
    params = {} if collection_id is None else {"collection_id": collection_id}
    response = client.get("/api/v1/source-archives", headers=headers, params=params)
    (item,) = response.json()["items"]
    return item["id"]


class TestFolderListing:
    def test_lists_a_folders_archives_by_name(
        self, client, auth_headers, listing, make_collection, make_source_archive
    ) -> None:
        folder = make_collection("Kits")
        for key in ("kits/c.rar", "kits/a.zip", "kits/b.7z"):
            make_source_archive(listing, key, collection=folder)

        response = client.get(
            "/api/v1/source-archives",
            headers=auth_headers,
            params={"collection_id": folder.id},
        )

        assert [item["name"] for item in response.json()["items"]] == [
            "a.zip",
            "b.7z",
            "c.rar",
        ]

    def test_leaves_out_archives_of_other_folders(
        self, client, auth_headers, listing, make_collection, make_source_archive
    ) -> None:
        folder = make_collection("Kits")
        make_source_archive(listing, "other/kit.zip", collection=make_collection("O"))
        make_source_archive(listing, "kit.zip")

        response = client.get(
            "/api/v1/source-archives",
            headers=auth_headers,
            params={"collection_id": folder.id},
        )

        assert response.json() == {"items": [], "total": 0}

    def test_describes_each_archive(
        self, client, auth_headers, listing, make_collection, make_source_archive
    ) -> None:
        folder = make_collection("Kits")
        archive = make_source_archive(
            listing,
            "kits/arm.tar.gz",
            collection=folder,
            size_bytes=2048,
            source_mtime=1_700_000_000.0,
        )

        response = client.get(
            "/api/v1/source-archives",
            headers=auth_headers,
            params={"collection_id": folder.id},
        )

        assert response.json()["items"] == [
            {
                "id": archive.id,
                "name": "arm.tar.gz",
                "format": "tar",
                "size_bytes": 2048,
                "modified_at": "2023-11-14T22:13:20",
                "collection_id": folder.id,
                "library_id": listing.id,
                "library_name": listing.name,
            }
        ]

    def test_lists_root_archives_to_an_administrator(
        self, client, auth_headers, listing, make_source_archive
    ) -> None:
        make_source_archive(listing, "kit.zip")

        response = client.get("/api/v1/source-archives", headers=auth_headers)

        assert [item["name"] for item in response.json()["items"]] == ["kit.zip"]

    def test_lists_no_root_archives_to_a_member(
        self, client, user_headers, listing, make_source_archive
    ) -> None:
        make_source_archive(listing, "kit.zip")

        response = client.get("/api/v1/source-archives", headers=user_headers())

        assert response.json() == {"items": [], "total": 0}

    def test_lists_a_shared_folders_archives_to_a_viewer(
        self,
        client,
        listing,
        make_user,
        headers_for,
        grant_role,
        make_collection,
        make_source_archive,
    ) -> None:
        viewer = make_user()
        folder = make_collection("Kits")
        grant_role(viewer, folder)
        make_source_archive(listing, "kits/kit.zip", collection=folder)

        response = client.get(
            "/api/v1/source-archives",
            headers=headers_for(viewer),
            params={"collection_id": folder.id},
        )

        assert [item["name"] for item in response.json()["items"]] == ["kit.zip"]

    def test_refuses_a_folder_the_user_cannot_view(
        self, client, user_headers, listing, make_collection, make_source_archive
    ) -> None:
        folder = make_collection("Kits")
        make_source_archive(listing, "kits/kit.zip", collection=folder)

        response = client.get(
            "/api/v1/source-archives",
            headers=user_headers(),
            params={"collection_id": folder.id},
        )

        assert response.status_code == 403

    def test_refuses_a_trashed_folder(
        self, client, auth_headers, make_collection
    ) -> None:
        folder = make_collection("Kits", trashed=True)

        response = client.get(
            "/api/v1/source-archives",
            headers=auth_headers,
            params={"collection_id": folder.id},
        )

        assert response.status_code == 404

    def test_hides_archives_of_a_source_that_ignores_them(
        self, client, auth_headers, make_external_library, make_source_archive, tmp_path
    ) -> None:
        library = make_external_library(tmp_path)
        make_source_archive(library, "kit.zip")

        response = client.get("/api/v1/source-archives", headers=auth_headers)

        assert response.json()["items"] == []

    def test_hides_archives_of_a_disabled_source(
        self, client, auth_headers, make_external_library, make_source_archive, tmp_path
    ) -> None:
        library = make_external_library(tmp_path, archive_mode=LIST, enabled=False)
        make_source_archive(library, "kit.zip")

        response = client.get("/api/v1/source-archives", headers=auth_headers)

        assert response.json()["items"] == []

    def test_pages_archives_with_their_total(
        self, client, auth_headers, listing, make_source_archive
    ) -> None:
        for name in ("a.zip", "b.zip", "c.zip", "d.zip"):
            make_source_archive(listing, name)

        response = client.get(
            "/api/v1/source-archives",
            headers=auth_headers,
            params={"limit": 2, "offset": 2},
        )

        body = response.json()
        assert ([item["name"] for item in body["items"]], body["total"]) == (
            ["c.zip", "d.zip"],
            4,
        )

    def test_caps_a_page_at_five_hundred(self, client, auth_headers) -> None:
        response = client.get(
            "/api/v1/source-archives", headers=auth_headers, params={"limit": 501}
        )

        assert response.status_code == 422

    def test_requires_authentication(self, client) -> None:
        response = client.get("/api/v1/source-archives")

        assert response.status_code == 401

    def test_reads_a_folder_in_a_fixed_number_of_statements(
        self,
        db_session: Session,
        listing,
        make_user,
        make_collection,
        make_source_archive,
        sql_statements,
    ) -> None:
        admin = make_user(superuser=True)
        folder = make_collection("Kits")
        counts = []
        for size in (1, 40):
            for _ in range(size):
                make_source_archive(listing, collection=folder)
            with sql_statements.recording():
                source_archives.folder_archives(
                    db_session, admin, folder.id, limit=500, offset=0
                )
            counts.append(len(sql_statements.statements))

        assert counts[0] == counts[1]


class TestMountedDownload:
    def test_streams_the_archive_bytes(
        self, client, auth_headers, nas, make_external_library
    ) -> None:
        payload = os.urandom(3 * 1024 * 1024 + 17)
        _scanned(make_external_library, nas, "kit.zip", payload)

        response = client.get(
            f"/api/v1/source-archives/"
            f"{_archive_id(client, auth_headers, None)}/download",
            headers=auth_headers,
        )

        assert response.content == payload

    def test_names_the_download_after_the_archive(
        self, client, auth_headers, nas, make_external_library
    ) -> None:
        _scanned(make_external_library, nas, "Robot Kit.7z", b"7z bytes")

        response = client.get(
            f"/api/v1/source-archives/"
            f"{_archive_id(client, auth_headers, None)}/download",
            headers=auth_headers,
        )

        assert response.headers["content-disposition"].startswith("attachment")
        assert "Robot%20Kit.7z" in response.headers["content-disposition"]

    def test_refuses_an_archive_that_changed_since_the_scan(
        self, client, auth_headers, nas, make_external_library
    ) -> None:
        _scanned(make_external_library, nas, "kit.zip", b"scanned")
        archive_id = _archive_id(client, auth_headers, None)
        (nas / "kit.zip").write_bytes(b"replaced with other bytes")

        response = client.get(
            f"/api/v1/source-archives/{archive_id}/download", headers=auth_headers
        )

        assert (response.status_code, response.json()["detail"]) == (
            409,
            "source_archive_changed",
        )

    def test_reports_an_archive_gone_from_the_source(
        self, client, auth_headers, nas, make_external_library
    ) -> None:
        _scanned(make_external_library, nas, "kit.zip", b"scanned")
        archive_id = _archive_id(client, auth_headers, None)
        (nas / "kit.zip").unlink()

        response = client.get(
            f"/api/v1/source-archives/{archive_id}/download", headers=auth_headers
        )

        assert (response.status_code, response.json()["detail"]) == (
            410,
            "source_archive_missing",
        )

    def test_never_follows_an_archive_swapped_for_a_link(
        self, client, auth_headers, nas, tmp_path, make_external_library
    ) -> None:
        _scanned(make_external_library, nas, "kit.zip", b"scanned")
        archive_id = _archive_id(client, auth_headers, None)
        secret = tmp_path / "secret.zip"
        secret.write_bytes(b"scanned")
        (nas / "kit.zip").unlink()
        (nas / "kit.zip").symlink_to(secret)

        response = client.get(
            f"/api/v1/source-archives/{archive_id}/download", headers=auth_headers
        )

        assert response.status_code == 410

    def test_never_follows_a_folder_swapped_for_a_link(
        self, client, auth_headers, nas, tmp_path, make_external_library
    ) -> None:
        _scanned(make_external_library, nas, "kits/kit.zip", b"scanned")
        folder_id = _folder_id("kits")
        archive_id = _archive_id(client, auth_headers, folder_id)
        elsewhere = tmp_path / "elsewhere"
        elsewhere.mkdir()
        (elsewhere / "kit.zip").write_bytes(b"scanned")
        (nas / "kits" / "kit.zip").unlink()
        (nas / "kits").rmdir()
        (nas / "kits").symlink_to(elsewhere)

        response = client.get(
            f"/api/v1/source-archives/{archive_id}/download", headers=auth_headers
        )

        assert response.status_code == 410

    def test_reports_an_unmounted_source(
        self, client, auth_headers, nas, make_external_library
    ) -> None:
        _scanned(make_external_library, nas, "kit.zip", b"scanned")
        archive_id = _archive_id(client, auth_headers, None)
        (nas / "kit.zip").unlink()
        nas.rmdir()

        response = client.get(
            f"/api/v1/source-archives/{archive_id}/download", headers=auth_headers
        )

        assert (response.status_code, response.json()["detail"]) == (
            503,
            "library_source_unavailable",
        )

    def test_hides_an_archive_from_a_user_without_access(
        self, client, auth_headers, user_headers, nas, make_external_library
    ) -> None:
        _scanned(make_external_library, nas, "kit.zip", b"scanned")
        archive_id = _archive_id(client, auth_headers, None)

        response = client.get(
            f"/api/v1/source-archives/{archive_id}/download", headers=user_headers()
        )

        assert response.status_code == 404

    def test_lets_a_viewer_download_a_shared_folders_archive(
        self,
        client,
        auth_headers,
        nas,
        make_external_library,
        make_user,
        headers_for,
        grant_role,
        db_session,
    ) -> None:
        _scanned(make_external_library, nas, "kits/kit.zip", b"shared")
        viewer = make_user()
        folder_id = _folder_id("kits")
        grant_role(viewer, db_session.get(Collection, folder_id))
        archive_id = _archive_id(client, auth_headers, folder_id)

        response = client.get(
            f"/api/v1/source-archives/{archive_id}/download",
            headers=headers_for(viewer),
        )

        assert response.content == b"shared"

    def test_hides_an_archive_once_its_source_ignores_archives(
        self, client, auth_headers, nas, make_external_library, db_session
    ) -> None:
        library_id = _scanned(make_external_library, nas, "kit.zip", b"scanned")
        archive_id = _archive_id(client, auth_headers, None)
        library = db_session.get(ExternalLibrary, library_id)
        library.archive_mode = ExternalLibraryArchiveMode.IGNORE
        db_session.add(library)
        db_session.commit()

        response = client.get(
            f"/api/v1/source-archives/{archive_id}/download", headers=auth_headers
        )

        assert response.status_code == 404

    def test_requires_authentication(self, client) -> None:
        response = client.get("/api/v1/source-archives/1/download")

        assert response.status_code == 401


def _folder_id(path: str) -> int:
    """The id of the collection a scan mirrored for the folder ``path``."""
    with get_session_factory().scoped_session() as session:
        return session.exec(select(Collection.id).where(Collection.path == path)).one()


class _RemoteSource:
    """A remote source that hands out one archive's bytes, or a refusal."""

    def __init__(self, tmp_path: Path, payload: bytes | None, error: str | None):
        self.tmp_path = tmp_path
        self.payload = payload
        self.error = error
        self.expected = None

    @contextmanager
    def materialize(self, key: str, *, expected=None):
        self.expected = expected
        if self.error is not None:
            raise LibrarySourceError(self.error)
        path = self.tmp_path / "materialized.zip"
        path.write_bytes(self.payload or b"")
        try:
            yield SourceContent(path, expected)
        finally:
            path.unlink()


@pytest.fixture
def remote_archive(
    tmp_path: Path,
    db_session: Session,
    make_external_library,
    make_source_archive,
    monkeypatch,
):
    use_local_storage(tmp_path)
    library = make_external_library(
        "",
        source_kind=LibrarySourceKind.S3,
        archive_mode=LIST,
        root_identity=None,
    )
    archive = make_source_archive(library, "models/kit.zip", size_bytes=11)

    def serve(payload: bytes | None = None, *, error: str | None = None):
        source = _RemoteSource(tmp_path, payload, error)
        monkeypatch.setattr(
            source_archives,
            "source_for_library",
            lambda _library, *, scan_limits: source,
        )
        return source

    return archive, serve


class TestRemoteDownload:
    def test_streams_the_archive_bytes(
        self, client, auth_headers, remote_archive
    ) -> None:
        archive, serve = remote_archive
        serve(b"remote zip!")

        response = client.get(
            f"/api/v1/source-archives/{archive.id}/download", headers=auth_headers
        )

        assert response.content == b"remote zip!"

    def test_asks_the_source_for_the_scanned_size(
        self, client, auth_headers, remote_archive
    ) -> None:
        archive, serve = remote_archive
        source = serve(b"remote zip!")

        client.get(
            f"/api/v1/source-archives/{archive.id}/download", headers=auth_headers
        )

        assert (source.expected.key, source.expected.size) == ("models/kit.zip", 11)

    @pytest.mark.parametrize(
        ("error", "status", "detail"),
        [
            ("library_source_missing", 410, "source_archive_missing"),
            ("library_source_changed", 409, "source_archive_changed"),
            ("library_source_size_mismatch", 409, "source_archive_changed"),
            ("storage_connection_disabled", 503, "library_source_unavailable"),
        ],
    )
    def test_maps_a_source_refusal_to_its_reason(
        self, client, auth_headers, remote_archive, error, status, detail
    ) -> None:
        archive, serve = remote_archive
        serve(error=error)

        response = client.get(
            f"/api/v1/source-archives/{archive.id}/download", headers=auth_headers
        )

        assert (response.status_code, response.json()["detail"]) == (status, detail)
