"""Recovery drills: a lost server comes back from an encrypted snapshot repository.

Each drill works through the public HTTP API with the pinned Rustic executable. The
server is then lost with its database, managed files, retained archives and credentials
key. Only the repository, its password and the original paths remain. When this goes red,
an operator who did everything right may be unable to recover the library.
"""

from __future__ import annotations

import hashlib
import io
import random
import shutil
import tarfile
from collections.abc import Callable, Iterator
from pathlib import Path
from uuid import uuid4

import boto3
import httpx
import pytest
from botocore.config import Config as BotoConfig
from sqlalchemy import Engine, create_engine, event
from sqlmodel import SQLModel

from alembic import command
from app.core.config import _overlay, settings
from app.db.migrate import _alembic_config
from app.db.session import (
    SQLiteSessionFactory,
    _set_sqlite_pragmas,
    override_session_factory,
)
from app.db.url import normalize_database_url
from app.modules.storage.storage_backend.local import LocalStorageBackend
from app.modules.storage.storage_backend.runtime import bind_backend
from tests._vault_database import create_vault_database
from tests.containers import (
    S3_ACCESS_KEY,
    S3_SECRET_KEY,
    fresh_postgres_database,
    s3_endpoint,
)
from tests.e2e._backup_helpers import setup_and_login, sign_in
from tests.e2e._jobs import completed_job, finished_job
from tests.paths import FIXTURES_DIR

SNAPSHOTS = "/api/v1/snapshots"
SAMPLE = (FIXTURES_DIR / "sample.gcode").read_bytes()
BRACKET = SAMPLE + b"; bracket\n"
HINGE = SAMPLE + b"; hinge\n"


def _incompressible_gcode(size: int) -> bytes:
    noise = random.Random(7).randbytes(size // 2).hex()
    lines = [f"; {noise[start : start + 120]}" for start in range(0, size, 120)]
    return SAMPLE + "\n".join(lines).encode() + b"\n"


def _repository_file_hashes(folder: Path) -> dict[str, str]:
    return {
        path.relative_to(folder).as_posix(): hashlib.sha256(
            path.read_bytes()
        ).hexdigest()
        for path in folder.rglob("*")
        if path.is_file()
    }


def _stored_bytes(folder: Path) -> int:
    return sum(path.stat().st_size for path in folder.rglob("*") if path.is_file())


class Server:
    """One PrintStash server, which a drill can lose and set up again."""

    def __init__(
        self, api: httpx.AsyncClient, root: Path, new_database: Callable[[], Engine]
    ) -> None:
        self.api = api
        self.root = root
        self.headers: dict[str, str] = {}
        self._new_database = new_database
        self._unconfigured = dict(_overlay)
        self._engine = self._start()

    def _start(self) -> Engine:
        _overlay.clear()
        _overlay.update(self._unconfigured)
        _overlay["secrets_key"] = f"drill-secrets-key-{uuid4().hex}"
        for name in ("data_dir", "thumb_dir", "staging_dir", "backup_dir"):
            Path(_overlay[name]).mkdir(exist_ok=True)
        engine = self._new_database()
        _overlay["db_url"] = engine.url.render_as_string(hide_password=False)
        override_session_factory(SQLiteSessionFactory(engine))
        bind_backend(LocalStorageBackend())
        return engine

    def stop(self) -> None:
        self._engine.dispose()

    async def set_up(self) -> None:
        self.api.cookies.clear()
        session = await self.api.post("/api/v1/setup/session")
        assert session.status_code == 200, session.text
        self.api.headers["X-PrintStash-Setup-CSRF"] = session.json()["csrf"]
        self.headers = await setup_and_login(self.api, self.root)

    async def lose(self) -> None:
        """Replace the server: the paths are the same and nothing on them survives."""
        self.stop()
        for name in ("data_dir", "thumb_dir", "staging_dir", "backup_dir"):
            shutil.rmtree(getattr(settings, name))
        self._engine = self._start()
        await self.set_up()
        assert await self.model_names() == []

    async def get(self, path: str) -> httpx.Response:
        response = await self.api.get(path, headers=self.headers)
        assert response.status_code == 200, response.text
        return response

    async def post(self, path: str, body: dict | None = None) -> httpx.Response:
        return await self.api.post(path, headers=self.headers, json=body or {})

    async def upload(self, name: str, content: bytes) -> None:
        accepted = await self.api.post(
            "/api/v1/ingest/orca",
            headers=self.headers,
            files={"file": (f"{name}.gcode", content, "text/plain")},
            data={"model_name": name},
        )
        await completed_job(self.api, accepted, self.headers)

    async def model_names(self) -> list[str]:
        return [model["name"] for model in (await self.get("/api/v1/models")).json()]

    async def _model_id(self, name: str) -> int:
        models = (await self.get("/api/v1/models")).json()
        return next(model["id"] for model in models if model["name"] == name)

    async def purge(self, name: str) -> None:
        path = f"/api/v1/models/{await self._model_id(name)}"
        trashed = await self.api.delete(path, headers=self.headers)
        assert trashed.status_code == 204, trashed.text
        purged = await self.api.delete(f"{path}/purge", headers=self.headers)
        assert purged.status_code == 200, purged.text

    async def artifact(self, name: str) -> bytes:
        detail = await self.get(f"/api/v1/models/{await self._model_id(name)}")
        file_id = detail.json()["files"][0]["id"]
        return (await self.get(f"/api/v1/files/{file_id}/download")).content

    async def connect(self, profile: dict | None) -> int | None:
        if profile is None:
            return None
        created = await self.post("/api/v1/storage-connections", profile)
        assert created.status_code == 201, created.text
        return created.json()["id"]

    async def new_password(self) -> str:
        issued = await self.post(f"{SNAPSHOTS}/password")
        assert issued.status_code == 200, issued.text
        return issued.json()["password"]

    async def enroll(
        self,
        mode: str,
        name: str,
        password: str,
        *,
        connection_id: int | None = None,
        primary_id: str | None = None,
    ) -> httpx.Response:
        return await self.post(
            f"{SNAPSHOTS}/repositories",
            {
                "mode": mode,
                "name": name,
                "location": name,
                "connection_id": connection_id,
                "primary_id": primary_id,
                "password": password,
                "confirmed": True,
            },
        )

    async def create_repository(
        self,
        name: str,
        *,
        connection_id: int | None = None,
        primary_id: str | None = None,
    ) -> str:
        password = await self.new_password()
        accepted = await self.enroll(
            "create", name, password, connection_id=connection_id, primary_id=primary_id
        )
        await completed_job(self.api, accepted, self.headers)
        return password

    async def open_repository(
        self, name: str, password: str, *, connection_id: int | None = None
    ) -> None:
        accepted = await self.enroll(
            "open", name, password, connection_id=connection_id
        )
        await completed_job(self.api, accepted, self.headers)
        await self.run(name, "refresh")

    async def repository(self, name: str) -> dict:
        overview = (await self.get(SNAPSHOTS)).json()
        return next(row for row in overview["repositories"] if row["name"] == name)

    async def start(self, name: str, action: str, **subject: str) -> httpx.Response:
        repository = await self.repository(name)
        return await self.post(
            f"{SNAPSHOTS}/repositories/{repository['id']}/{action}",
            {"revision": repository["revision"], **subject},
        )

    async def run(self, name: str, action: str, **subject: str) -> dict:
        accepted = await self.start(name, action, **subject)
        return await completed_job(self.api, accepted, self.headers)

    async def entries(self, name: str) -> list[dict]:
        repository = await self.repository(name)
        page = await self.get(
            f"{SNAPSHOTS}/repositories/{repository['id']}/entries?offset=0&limit=25"
        )
        return page.json()["items"]

    async def snapshot(self, name: str) -> dict:
        known = {entry["snapshot_id"] for entry in await self.entries(name)}
        await self.run(name, "create")
        (created,) = [
            entry
            for entry in await self.entries(name)
            if entry["snapshot_id"] not in known
        ]
        return created

    async def prepare(self, name: str, snapshot_id: str) -> str:
        job = await self.run(name, "export", snapshot_id=snapshot_id)
        return job["result"]["export_id"]

    async def restore(self, name: str, snapshot_id: str) -> None:
        export_id = await self.prepare(name, snapshot_id)
        restored = await self.post(
            f"{SNAPSHOTS}/exports/{export_id}/restore", {"confirmed": True}
        )
        assert restored.status_code == 200, restored.text
        self.headers = await sign_in(self.api)


@pytest.fixture(autouse=True)
def rustic_executable() -> None:
    if shutil.which("rustic") is None:
        pytest.fail(
            "Rustic is not on PATH: run scripts/install-rustic.sh <directory> "
            "and add that directory to PATH"
        )


@pytest.fixture
def repositories(tmp_path: Path, e2e_db, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The disk that outlives the server."""
    root = tmp_path / "repositories"
    root.mkdir()
    monkeypatch.setitem(_overlay, "rustic_root", root)
    return root


@pytest.fixture
def server(
    api: httpx.AsyncClient, tmp_path: Path, repositories: Path
) -> Iterator[Server]:
    def new_database() -> Engine:
        path = tmp_path / f"{uuid4().hex}.sqlite"
        create_vault_database(path)
        engine = create_engine(
            f"sqlite:///{path}", connect_args={"check_same_thread": False}
        )
        event.listen(engine, "connect", _set_sqlite_pragmas)
        return engine

    running = Server(api, tmp_path, new_database)
    yield running
    running.stop()


@pytest.fixture
def postgres_server(
    api: httpx.AsyncClient, tmp_path: Path, repositories: Path
) -> Iterator[Server]:
    def new_database() -> Engine:
        url = fresh_postgres_database("rustic_drill")
        engine = create_engine(normalize_database_url(url))
        SQLModel.metadata.create_all(engine)
        command.stamp(_alembic_config(url), "head")
        return engine

    running = Server(api, tmp_path, new_database)
    yield running
    running.stop()


@pytest.fixture
def s3_profile() -> Iterator[dict]:
    endpoint = s3_endpoint()
    bucket = f"rustic-drill-{uuid4().hex[:12]}"
    client = boto3.client(
        "s3",
        endpoint_url=endpoint,
        region_name="us-east-1",
        aws_access_key_id=S3_ACCESS_KEY,
        aws_secret_access_key=S3_SECRET_KEY,
        config=BotoConfig(s3={"addressing_style": "path"}),
    )
    client.create_bucket(Bucket=bucket)
    try:
        yield {
            "name": "Off-site bucket",
            "kind": "s3",
            "purpose": "backup",
            "configuration": {
                "provider": "s3_self_hosted",
                "bucket": bucket,
                "endpoint_url": endpoint,
                "region": "us-east-1",
                "root": "off-site",
                "addressing_style": "path",
            },
            "secrets": {"access_key": S3_ACCESS_KEY, "secret_key": S3_SECRET_KEY},
        }
    finally:
        for page in client.get_paginator("list_objects_v2").paginate(Bucket=bucket):
            for item in page.get("Contents", []):
                client.delete_object(Bucket=bucket, Key=item["Key"])
        client.delete_bucket(Bucket=bucket)


@pytest.fixture(params=["local", pytest.param("s3", marks=pytest.mark.s3)])
def replica_profile(request: pytest.FixtureRequest) -> dict | None:
    if request.param == "local":
        return None
    return request.getfixturevalue("s3_profile")


class TestSnapshotCreation:
    @pytest.mark.asyncio
    async def test_stores_unchanged_files_once(
        self, server: Server, repositories: Path
    ) -> None:
        await server.set_up()
        await server.upload("Large plate", _incompressible_gcode(8 * 1024**2))
        await server.create_repository("nightly")
        first = await server.snapshot("nightly")
        stored = _stored_bytes(repositories / "nightly")
        await server.upload("Hinge", HINGE)

        second = await server.snapshot("nightly")

        growth = _stored_bytes(repositories / "nightly") - stored
        assert second["size_bytes"] > first["size_bytes"] > 8 * 1024**2
        assert 0 < second["added_bytes"] < first["added_bytes"] / 4
        assert 0 < growth < stored / 4


class TestSnapshotRecovery:
    @pytest.mark.parametrize(
        ("date", "name", "content"),
        [
            pytest.param(0, "Bracket", BRACKET, id="older"),
            pytest.param(1, "Hinge", HINGE, id="newer"),
        ],
    )
    @pytest.mark.asyncio
    async def test_recovers_either_date_on_a_replacement_installation(
        self, server: Server, date: int, name: str, content: bytes
    ) -> None:
        await server.set_up()
        await server.upload("Bracket", BRACKET)
        password = await server.create_repository("nightly")
        older = await server.snapshot("nightly")
        await server.purge("Bracket")
        await server.upload("Hinge", HINGE)
        newer = await server.snapshot("nightly")
        await server.lose()
        await server.open_repository("nightly", password)
        chosen = (older, newer)[date]["snapshot_id"]

        await server.restore("nightly", chosen)

        assert await server.model_names() == [name]
        assert await server.artifact(name) == content

    @pytest.mark.asyncio
    async def test_finds_a_newer_snapshot_after_restoring_an_older_one(
        self, server: Server
    ) -> None:
        await server.set_up()
        await server.upload("Bracket", BRACKET)
        await server.create_repository("nightly")
        older = await server.snapshot("nightly")
        await server.upload("Hinge", HINGE)
        newer = await server.snapshot("nightly")
        await server.restore("nightly", older["snapshot_id"])

        await server.run("nightly", "refresh")

        assert {entry["snapshot_id"] for entry in await server.entries("nightly")} == {
            older["snapshot_id"],
            newer["snapshot_id"],
        }

    @pytest.mark.asyncio
    async def test_unlocks_the_restored_repository_with_its_right_to_clean_up(
        self, server: Server
    ) -> None:
        await server.set_up()
        password = await server.create_repository("nightly")
        created = await server.repository("nightly")
        first = await server.snapshot("nightly")
        latest = await server.snapshot("nightly")
        await server.lose()
        await server.open_repository("nightly", password)
        await server.restore("nightly", latest["snapshot_id"])
        locked = await server.repository("nightly")
        assert (locked["id"], locked["state"]) == (created["id"], "locked")
        path = f"{SNAPSHOTS}/repositories/{locked['id']}"

        refused = await finished_job(
            server.api,
            await server.start("nightly", "unlock", password="not-the-saved-one"),
            server.headers,
        )
        await server.run("nightly", "unlock", password=password)

        assert refused["error"] == "rustic_password_rejected"
        opened = await server.repository("nightly")
        assert (opened["id"], opened["rustic_id"]) == (
            created["id"],
            created["rustic_id"],
        )
        assert (opened["state"], opened["enabled"]) == ("ready", False)
        allowed = await server.api.patch(
            path,
            headers=server.headers,
            json={
                "revision": opened["revision"],
                "enabled": True,
                "automatic": False,
                "time_utc": "02:00",
            },
        )
        assert allowed.status_code == 200, allowed.text
        await server.run("nightly", "verify", snapshot_id=first["snapshot_id"])
        preview = await server.post(
            f"{path}/retention",
            {
                "revision": allowed.json()["revision"],
                "action": "preview",
                "daily": 7,
                "weekly": 4,
                "monthly": 12,
            },
        )
        reviewed = await completed_job(server.api, preview, server.headers)
        assert reviewed["result"]["forget"]["candidates"] == []

    @pytest.mark.asyncio
    async def test_recovers_from_a_replica_after_losing_the_primary(
        self, server: Server, repositories: Path, replica_profile: dict | None
    ) -> None:
        await server.set_up()
        await server.upload("Bracket", BRACKET)
        await server.create_repository("nightly")
        await server.snapshot("nightly")
        password = await server.create_repository(
            "replica",
            connection_id=await server.connect(replica_profile),
            primary_id=(await server.repository("nightly"))["id"],
        )
        await server.upload("Hinge", HINGE)
        source = await server.snapshot("nightly")
        shutil.rmtree(repositories / "nightly")
        await server.lose()
        await server.open_repository(
            "replica", password, connection_id=await server.connect(replica_profile)
        )
        (copied,) = [
            entry
            for entry in await server.entries("replica")
            if entry["original"] == source["snapshot_id"]
        ]

        await server.restore("replica", copied["snapshot_id"])

        assert sorted(await server.model_names()) == ["Bracket", "Hinge"]
        assert await server.artifact("Hinge") == HINGE

    @pytest.mark.s3
    @pytest.mark.asyncio
    async def test_recovers_from_s3_without_a_local_repository(
        self, server: Server, repositories: Path, s3_profile: dict
    ) -> None:
        await server.set_up()
        await server.upload("Bracket", BRACKET)
        password = await server.create_repository(
            "offsite", connection_id=await server.connect(s3_profile)
        )
        snapshot = await server.snapshot("offsite")
        await server.lose()
        await server.open_repository(
            "offsite", password, connection_id=await server.connect(s3_profile)
        )

        await server.restore("offsite", snapshot["snapshot_id"])

        assert await server.artifact("Bracket") == BRACKET
        assert list(repositories.iterdir()) == []

    @pytest.mark.postgres
    @pytest.mark.asyncio
    async def test_recovers_a_postgres_installation_into_an_empty_database(
        self, postgres_server: Server
    ) -> None:
        server = postgres_server
        await server.set_up()
        await server.upload("Bracket", BRACKET)
        written = await server.post(
            "/api/v1/documents",
            {"name": "Bracket instructions", "body": "Mount the shelf"},
        )
        assert written.status_code == 201, written.text
        password = await server.create_repository("nightly")
        snapshot = await server.snapshot("nightly")
        await server.lose()
        await server.open_repository("nightly", password)

        await server.restore("nightly", snapshot["snapshot_id"])

        document = await server.get(f"/api/v1/documents/{written.json()['id']}")
        assert document.json()["body"] == "Mount the shelf"
        assert await server.artifact("Bracket") == BRACKET


class TestSnapshotExport:
    @pytest.mark.asyncio
    async def test_downloads_a_snapshot_as_a_standalone_archive(
        self, server: Server
    ) -> None:
        await server.set_up()
        await server.upload("Bracket", BRACKET)
        await server.create_repository("nightly")
        snapshot = await server.snapshot("nightly")
        export_id = await server.prepare("nightly", snapshot["snapshot_id"])

        downloaded = await server.get(f"{SNAPSHOTS}/exports/{export_id}/download")

        with tarfile.open(fileobj=io.BytesIO(downloaded.content), mode="r:gz") as tar:
            contents = []
            for member in tar.getmembers():
                if member.isfile():
                    stream = tar.extractfile(member)
                    assert stream is not None
                    contents.append(stream.read())
        assert BRACKET in contents

    @pytest.mark.asyncio
    async def test_refuses_a_snapshot_with_a_missing_pack(
        self, server: Server, repositories: Path
    ) -> None:
        await server.set_up()
        await server.upload("Bracket", BRACKET)
        await server.create_repository("nightly")
        snapshot = await server.snapshot("nightly")
        packs = [
            path
            for path in (repositories / "nightly/data").rglob("*")
            if path.is_file()
        ]
        max(packs, key=lambda pack: pack.stat().st_size).unlink()

        accepted = await server.start(
            "nightly", "export", snapshot_id=snapshot["snapshot_id"]
        )
        job = await finished_job(server.api, accepted, server.headers)

        assert job["state"] == "failed", job
        assert not (job["result"] or {}).get("export_id")
        assert await server.artifact("Bracket") == BRACKET


class TestRepositoryOpening:
    @pytest.mark.asyncio
    async def test_writes_nothing_to_the_opened_repository(
        self, server: Server, repositories: Path
    ) -> None:
        await server.set_up()
        await server.upload("Bracket", BRACKET)
        password = await server.create_repository("nightly")
        snapshot = await server.snapshot("nightly")
        written = _repository_file_hashes(repositories / "nightly")
        await server.lose()

        await server.open_repository("nightly", password)
        await server.prepare("nightly", snapshot["snapshot_id"])

        assert (await server.repository("nightly"))["enabled"] is False
        assert _repository_file_hashes(repositories / "nightly") == written

    @pytest.mark.asyncio
    async def test_refuses_the_wrong_recovery_password(
        self, server: Server, repositories: Path
    ) -> None:
        await server.set_up()
        await server.create_repository("nightly")
        written = _repository_file_hashes(repositories / "nightly")
        await server.lose()

        accepted = await server.enroll("open", "nightly", await server.new_password())
        job = await finished_job(server.api, accepted, server.headers)

        assert job["state"] == "failed", job
        assert (await server.repository("nightly"))["state"] != "ready"
        assert _repository_file_hashes(repositories / "nightly") == written
