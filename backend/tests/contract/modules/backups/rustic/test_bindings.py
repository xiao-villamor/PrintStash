"""A saved destination and the pinned Rustic release agree on where bytes go.

PrintStash inspects the destination with its own client and Rustic writes it with
another. If they disagreed on a prefix or an address, a folder proven empty would not
be the one initialized. The real executable and a real object store settle that.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import boto3
import pytest
from botocore.config import Config
from sqlmodel import Session

from app.core.config import _overlay
from app.db.models.rustic import RusticRepository
from app.modules.backups.rustic import bindings
from app.modules.backups.rustic.cli import Repository, Rustic, RusticError
from tests.containers import S3_ACCESS_KEY, S3_SECRET_KEY, s3_endpoint
from tests.factories.ops import build_storage_connection

MANIFEST = b'{"point": 1}'


@pytest.fixture
def client() -> Any:
    return boto3.client(
        "s3",
        endpoint_url=s3_endpoint(),
        aws_access_key_id=S3_ACCESS_KEY,
        aws_secret_access_key=S3_SECRET_KEY,
        region_name="us-east-1",
        config=Config(s3={"addressing_style": "path"}),
    )


@pytest.fixture
def bucket(client: Any) -> Iterator[str]:
    name = f"printstash-bindings-{uuid.uuid4().hex[:12]}"
    client.create_bucket(Bucket=name)
    yield name
    pages = client.get_paginator("list_objects_v2").paginate(Bucket=name)
    for key in filter(None, pages.search("Contents[].Key")):
        client.delete_object(Bucket=name, Key=key)
    client.delete_bucket(Bucket=name)


@pytest.fixture
def local(db_session: Session, tmp_path: Path) -> Repository:
    disk = tmp_path / "disk"
    disk.mkdir()
    _overlay["rustic_root"] = disk
    return bindings.resolve(
        db_session,
        RusticRepository(
            name="Disk", location="main", target="", password_secret="local-password"
        ),
    )


@pytest.fixture
def remote(db_session: Session) -> Callable[..., Repository]:
    """Resolve the repository of a saved S3 connection."""

    def resolve(bucket: str, *, secret_key: str = S3_SECRET_KEY) -> Repository:
        connection = build_storage_connection(
            db_session,
            config_json=json.dumps(
                {
                    "provider": "s3_self_hosted",
                    "bucket": bucket,
                    "root": "studio",
                    "region": "us-east-1",
                    "endpoint_url": s3_endpoint(),
                }
            ),
            secret_json=json.dumps(
                {"access_key": S3_ACCESS_KEY, "secret_key": secret_key}
            ),
        )
        return bindings.resolve(
            db_session,
            RusticRepository(
                name="Offsite",
                location="offsite",
                connection_id=connection.id,
                target="",
                password_secret="remote-password",
            ),
        )

    return resolve


class TestInitialize:
    def test_creates_a_local_repository(self, local: Repository) -> None:
        created = bindings.initialize(Rustic(), local)

        assert Rustic().identity(local) == created

    def test_creates_the_first_repository_of_an_installation(
        self, db_session: Session, tmp_path: Path
    ) -> None:
        _overlay["data_root"] = tmp_path
        _overlay["rustic_root"] = tmp_path / "repositories"
        repository = bindings.resolve(
            db_session,
            RusticRepository(
                name="Disk", location="main", target="", password_secret="password"
            ),
        )

        created = bindings.initialize(Rustic(), repository)

        assert Rustic().identity(repository) == created

    def test_keeps_an_existing_local_repository(self, local: Repository) -> None:
        created = bindings.initialize(Rustic(), local)

        with pytest.raises(RusticError, match="^rustic_repository_not_empty$"):
            bindings.initialize(Rustic(), local)

        assert Rustic().identity(local) == created

    @pytest.mark.s3
    def test_creates_an_s3_repository_beneath_the_saved_prefix(
        self, client: Any, bucket: str, remote: Callable[..., Repository]
    ) -> None:
        repository = remote(bucket)

        created = bindings.initialize(Rustic(), repository)

        assert Rustic().identity(repository) == created
        listed = client.list_objects_v2(Bucket=bucket)["Contents"]
        assert "studio/offsite/config" in {item["Key"] for item in listed}
        assert all(item["Key"].startswith("studio/offsite/") for item in listed)

    @pytest.mark.s3
    def test_keeps_an_existing_s3_repository(
        self, bucket: str, remote: Callable[..., Repository]
    ) -> None:
        repository = remote(bucket)
        created = bindings.initialize(Rustic(), repository)

        with pytest.raises(RusticError, match="^rustic_repository_not_empty$"):
            bindings.initialize(Rustic(), repository)

        assert Rustic().identity(repository) == created


@pytest.mark.s3
class TestRequireEmpty:
    @pytest.mark.parametrize(
        "neighbor",
        [
            pytest.param("studio/offsite2/config", id="longer-sibling"),
            pytest.param("studio/printstash-backups/a.tar.gz", id="archives"),
        ],
    )
    def test_ignores_a_neighboring_prefix(
        self,
        client: Any,
        bucket: str,
        remote: Callable[..., Repository],
        neighbor: str,
    ) -> None:
        client.put_object(Bucket=bucket, Key=neighbor, Body=b"neighbor")
        repository = remote(bucket)

        bindings.require_empty(repository)

        with pytest.raises(RusticError, match="^rustic_repository_missing$"):
            Rustic().identity(repository)

    @pytest.mark.parametrize("key", ["kept.stl", "data/ab/kept"])
    def test_refuses_a_prefix_with_contents(
        self, client: Any, bucket: str, remote: Callable[..., Repository], key: str
    ) -> None:
        client.put_object(Bucket=bucket, Key=f"studio/offsite/{key}", Body=b"kept")

        with pytest.raises(RusticError, match="^rustic_repository_not_empty$"):
            bindings.require_empty(remote(bucket))

    def test_never_takes_a_missing_bucket_for_an_empty_one(
        self, remote: Callable[..., Repository]
    ) -> None:
        with pytest.raises(RusticError, match="^rustic_storage_unavailable$"):
            bindings.require_empty(remote(f"absent-{uuid.uuid4().hex[:12]}"))

    def test_names_rejected_credentials(
        self, bucket: str, remote: Callable[..., Repository]
    ) -> None:
        with pytest.raises(RusticError, match="^rustic_storage_signature_invalid$"):
            bindings.require_empty(remote(bucket, secret_key="wrong-secret"))


@pytest.mark.s3
class TestReplica:
    def test_receives_a_local_snapshot(
        self,
        tmp_path: Path,
        local: Repository,
        bucket: str,
        remote: Callable[..., Repository],
    ) -> None:
        source = tmp_path / "source"
        source.mkdir()
        (source / "manifest.json").write_bytes(MANIFEST)
        cli = Rustic()
        bindings.initialize(cli, local)
        snapshot_id = cli.backup(local, source, ("run:1",))
        replica = remote(bucket)
        bindings.require_empty(replica)

        cli.copy(local, replica, snapshot_id, initialize=True)

        (copied,) = cli.snapshots(replica)
        assert copied.original == snapshot_id
        assert cli.manifest(replica, copied.id) == MANIFEST
