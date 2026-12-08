"""Real provider failures reach the StorageBackend contract by their error type.

A missing object must read as absent and a create-only publication over an
existing object as a collision on every pinned provider. These cases pin that
translation against Nextcloud WebDAV, OpenSSH SFTP, and SeaweedFS S3, so the
adapter can classify by the binding's exception types rather than message text.
"""

from __future__ import annotations

import uuid

import boto3
import pytest

from app.modules.storage.storage_backend.contracts import StorageCollisionError
from app.modules.storage.storage_opendal import OpenDALStorageBackend
from app.modules.storage.storage_providers import TransportKind, TransportSpec
from tests.containers import (
    S3_ACCESS_KEY,
    S3_SECRET_KEY,
    nextcloud_endpoint,
    openssh_endpoint,
    s3_endpoint,
)

pytestmark = pytest.mark.contract

PROVIDERS = [
    pytest.param("webdav", marks=pytest.mark.remote_storage),
    pytest.param("sftp", marks=pytest.mark.remote_storage),
    pytest.param("s3", marks=pytest.mark.s3),
]


def _backend(provider: str) -> tuple[OpenDALStorageBackend, str]:
    """A ready backend for ``provider`` and a fresh root its keys live under."""
    root = f"errors-{provider}-{uuid.uuid4().hex[:8]}"
    if provider == "webdav":
        spec = TransportSpec(
            kind=TransportKind.WEBDAV,
            provider="nextcloud",
            namespace=root,
            options={
                "endpoint_url": f"{nextcloud_endpoint()}/remote.php/dav/files/admin",
                "root": root,
                "username": "admin",
                "password": "contract-only",
            },
        )
    elif provider == "sftp":
        host, port, host_key = openssh_endpoint()
        spec = TransportSpec(
            kind=TransportKind.SFTP,
            provider="sftp",
            namespace=root,
            options={
                "host": host,
                "port": port,
                "username": "contract",
                "password": "contract-only",
                "host_key": host_key,
                "root": root,
            },
        )
    else:
        boto3.client(
            "s3",
            endpoint_url=s3_endpoint(),
            region_name="us-east-1",
            aws_access_key_id=S3_ACCESS_KEY,
            aws_secret_access_key=S3_SECRET_KEY,
        ).create_bucket(Bucket=root)
        spec = TransportSpec(
            kind=TransportKind.S3,
            provider="s3",
            namespace=root,
            options={
                "bucket": root,
                "endpoint_url": s3_endpoint(),
                "region": "us-east-1",
                "access_key": S3_ACCESS_KEY,
                "secret_key": S3_SECRET_KEY,
                "root": root,
                "addressing_style": "path",
            },
        )
    backend = OpenDALStorageBackend(spec)
    if provider == "sftp":
        backend.provision_root()
    backend.ensure_setup()
    return backend, root


class TestMissingObject:
    @pytest.mark.parametrize("provider", PROVIDERS)
    def test_size_of_a_missing_object_is_not_found(self, provider: str) -> None:
        backend, root = _backend(provider)

        with pytest.raises(FileNotFoundError):
            backend.stat_size(f"{root}/missing.stl")

    @pytest.mark.parametrize("provider", PROVIDERS)
    def test_reading_a_missing_object_is_not_found(self, provider: str) -> None:
        backend, root = _backend(provider)

        with pytest.raises(FileNotFoundError):
            with backend.open_reader(f"{root}/missing.stl") as reader:
                reader.read()

    @pytest.mark.parametrize("provider", PROVIDERS)
    def test_metadata_of_a_missing_object_is_absent(self, provider: str) -> None:
        backend, root = _backend(provider)

        assert backend.object_info(f"{root}/missing.stl") is None


class TestDuplicateCreate:
    @pytest.mark.parametrize("provider", PROVIDERS)
    def test_a_second_create_collides_without_replacing_the_original(
        self, provider: str
    ) -> None:
        backend, root = _backend(provider)
        key = f"{root}/nested/part.stl"
        backend.create_bytes(b"first bytes", key)

        with pytest.raises(StorageCollisionError):
            backend.create_bytes(b"replacement bytes", key)

        assert backend.stat_size(key) == len(b"first bytes")
