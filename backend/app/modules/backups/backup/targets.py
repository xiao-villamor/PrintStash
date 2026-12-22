"""Backup target identity, configuration and storage location discovery."""

from __future__ import annotations

import hashlib
import json
import threading
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit, urlunsplit

from app.core.config import _overlay, settings
from app.core.logging import get_logger
from app.db.models import (
    OwnedStorageObject,
)
from app.modules.backups.backup.archive_names import has_archive_prefix
from app.modules.backups.backup.contracts import BackupOwnershipError

logger = get_logger(__name__)

_KEY_PREFIX = "printstash-backups/"

_LEGACY_KEY_PREFIX = "nexus3d-backups/"

_KEY_PREFIXES = (_KEY_PREFIX, _LEGACY_KEY_PREFIX)

S3Configuration = tuple[str, str, str, str, str]


class BackupConfigUnstableError(RuntimeError):
    """Settings changed during a target snapshot; retry the next operation."""


# ---------------------------------------------------------------------------
# S3 client for backup operations (independent from vault S3)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class BucketArchive:
    """One object of the bucket that is named like an archive. Nothing is proven."""

    key: str
    name: str
    prefix: str
    namespace: str


@dataclass(frozen=True)
class BackupS3Target:
    """The bucket one operation works on, with the client that reaches it.

    An owned object is always addressed by its immutable identity, so no method
    here can read an object that took the place of the recorded one.
    """

    client: Any
    bucket: str
    signature: str
    provider_ref: str = ""
    endpoint: str | None = None

    @property
    def storage_target(self):
        from app.modules.storage.storage_identity import s3_target

        if self.endpoint is None:
            return None
        return s3_target(endpoint=self.endpoint, bucket=self.bucket)

    @property
    def namespace(self) -> str:
        """The ledger namespace new archives are published under."""
        return f"{self.bucket}/{_KEY_PREFIX}"

    def namespace_for(self, key: str) -> str | None:
        """The ledger namespace of an archive key, if it is one."""
        prefix = s3_key_prefix(key)
        return None if prefix is None else f"{self.bucket}/{prefix}"

    def listed_archives(self) -> Iterator[BucketArchive]:
        """List the bucket page by page, as the caller consumes it."""
        paginator = self.client.get_paginator("list_objects_v2")
        for prefix in _KEY_PREFIXES:
            for page in paginator.paginate(Bucket=self.bucket, Prefix=prefix):
                for obj in page.get("Contents", []):
                    key = str(obj.get("Key", ""))
                    name = key.rsplit("/", 1)[-1]
                    if has_archive_prefix(name):
                        yield BucketArchive(
                            key=key,
                            name=name,
                            prefix=prefix,
                            namespace=f"{self.bucket}/{prefix}",
                        )

    def head_owned(self, row: OwnedStorageObject) -> dict:
        return self.client.head_object(
            **_s3_object_kwargs(bucket=self.bucket, key=row.key, row=row)
        )

    def get_owned(self, row: OwnedStorageObject) -> dict:
        return self.client.get_object(
            **_s3_object_kwargs(bucket=self.bucket, key=row.key, row=row)
        )

    def confirm_owned(self, row: OwnedStorageObject) -> None:
        """Ask again, after a read, whether the object is still the recorded one."""
        require_owned_identity(self.head_owned(row), row)

    def holds(self, row: OwnedStorageObject) -> bool:
        """Whether the bucket still has the exact archive this row accounts for.

        An archive this product created also carries the row's creation token. An
        adopted one never had a token.
        """
        head = self.head_owned(row)
        return (
            int(head.get("ContentLength", -1)) == row.size_bytes
            and (not row.etag or str(head.get("ETag", "")) == row.etag)
            and (not row.version_id or str(head.get("VersionId", "")) == row.version_id)
            and (
                row.object_kind == "backup-legacy"
                or head.get("Metadata", {}).get("printstash-create-token") == row.token
            )
        )

    def observe(self, key: str) -> dict:
        """Read what is at a key now. It must have an identity to pin later reads."""
        head = self.client.head_object(Bucket=self.bucket, Key=key)
        _require_remote_identity(head)
        return head

    def confirm_observed(self, key: str, observed: dict) -> None:
        """Require the object at a key to be the one an earlier response described."""
        _assert_same_s3_identity(
            self.client.head_object(
                **_s3_identity_kwargs(bucket=self.bucket, key=key, response=observed)
            ),
            observed,
        )


_backup_s3: Any = None  # compatibility seam used by existing tests

_backup_s3_target: BackupS3Target | None = None

_backup_s3_lock = threading.RLock()

_backup_s3_last_signature: str | None = None


def _backup_s3_config() -> S3Configuration:
    # Runtime configuration is applied to ``_overlay`` in one ``dict.update``
    # operation.  Snapshot that mapping once, rather than resolving five
    # attributes independently: a concurrent admin update must yield either
    # the old complete target or the new complete target, never a bucket from
    # one credential set combined with a secret from another.
    snapshot = dict(_overlay)
    frozen = settings._frozen  # type: ignore[attr-defined]

    def value(name: str, default: str) -> str:
        configured = snapshot.get(name)
        if configured is None:
            configured = getattr(frozen, name)
        return str(configured or default)

    return (
        value("backup_s3_bucket", ""),
        value("backup_s3_endpoint_url", ""),
        value("backup_s3_region", "auto"),
        value("backup_s3_access_key", ""),
        value("backup_s3_secret_key", ""),
    )


def s3_configuration() -> S3Configuration:
    """Read the complete target tuple atomically enough for env/admin flips.

    Runtime settings are ordinary attributes and an admin update changes more
    than one of them.  Never construct a client from a mixed bucket/credential
    tuple: retry until two consecutive snapshots agree.
    """
    previous = _backup_s3_config()
    for _ in range(3):
        current = _backup_s3_config()
        if current == previous:
            return current
        previous = current
    raise BackupConfigUnstableError("backup_s3_config_changed")


def _backup_s3_signature(
    config: S3Configuration | None = None,
) -> str:
    """Return a non-secret fingerprint of the effective S3 target."""
    values = config or _backup_s3_config()
    return hashlib.sha256("\x1f".join(values).encode()).hexdigest()


def _normalize_provider_endpoint(value: str) -> str:
    raw = str(value or "").strip()
    if not raw:
        return ""
    try:
        parsed = urlsplit(raw)
    except ValueError:
        raise ValueError("backup_s3_endpoint_invalid") from None
    if not parsed.scheme or not parsed.hostname:
        raise ValueError("backup_s3_endpoint_invalid")
    if parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise ValueError("backup_s3_endpoint_invalid")
    host = parsed.hostname.lower().rstrip(".")
    try:
        port = parsed.port
    except ValueError:
        raise ValueError("backup_s3_endpoint_invalid") from None
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    if port in {None, 80} and parsed.scheme.lower() == "http":
        netloc = host
    elif port in {None, 443} and parsed.scheme.lower() == "https":
        netloc = host
    else:
        netloc = host if port is None else f"{host}:{port}"
    return urlunsplit((parsed.scheme.lower(), netloc, parsed.path.rstrip("/"), "", ""))


def _backup_provider_ref(config: S3Configuration) -> str:
    _, endpoint, region, _, _ = config
    payload = {
        "backend": "backup-s3",
        "provider": "backup-s3",
        "transport": "s3",
        "endpoint": _normalize_provider_endpoint(endpoint),
        "region": str(region or "").strip().lower(),
        "addressing_style": "path",
    }
    return hashlib.sha256(
        json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()


def _get_backup_s3() -> Any:
    """Return a boto3 S3 client for the backup bucket, or None if not configured."""
    global _backup_s3, _backup_s3_target, _backup_s3_last_signature
    with _backup_s3_lock:
        try:
            config = s3_configuration()
        except BackupConfigUnstableError:
            # Fail closed rather than constructing a client from a mixed
            # bucket/endpoint/credential tuple. A later operation retries.
            _backup_s3 = False
            _backup_s3_target = None
            _backup_s3_last_signature = None
            return None
        bucket, endpoint, region, access_key, secret_key = config
        signature = _backup_s3_signature(config)
        # A disabled or failed target must not poison the cache after an admin
        # fixes credentials/endpoint.  The signature is intentionally hashed so
        # secrets never enter logs or reprs.
        if signature == _backup_s3_last_signature:
            return None if _backup_s3 is False else _backup_s3
        _backup_s3_last_signature = signature
        _backup_s3_target = None
        _backup_s3 = None
        if not bucket:
            _backup_s3 = False
            return None
        try:
            import boto3
            from botocore.config import Config as BotoConfig

            kwargs: dict = {
                "service_name": "s3",
                "region_name": region,
                "aws_access_key_id": access_key or None,
                "aws_secret_access_key": secret_key or None,
                "config": BotoConfig(
                    signature_version="s3v4", s3={"addressing_style": "path"}
                ),
            }
            if endpoint:
                kwargs["endpoint_url"] = endpoint
            _backup_s3 = boto3.client(**kwargs)
            _backup_s3_target = BackupS3Target(
                client=_backup_s3,
                bucket=bucket,
                signature=signature,
                provider_ref=_backup_provider_ref(config),
                endpoint=endpoint,
            )
            logger.info("backup: S3 client initialised for configured target")
            return _backup_s3
        except Exception:
            logger.warning("backup: failed to initialise S3 client", exc_info=True)
            _backup_s3 = False
            # Do not memoize an outage forever; the next operation retries so
            # an endpoint becoming reachable does not require a process
            # restart.
            _backup_s3_last_signature = None
            return None


def configured_s3_target() -> BackupS3Target | None:
    """Capture client and bucket atomically for one backup operation."""
    with _backup_s3_lock:
        client = _get_backup_s3()
        if not client:
            return None
        target = _backup_s3_target
        if target is not None and target.client is client:
            return target
        # Tests and integrations replace _get_backup_s3 with a fake. Keep that
        # seam safe while still snapshotting the bucket for the operation.
        try:
            config = s3_configuration()
        except BackupConfigUnstableError:
            return None
        return BackupS3Target(
            client,
            config[0],
            _backup_s3_signature(config),
            _backup_provider_ref(config),
            config[1],
        )


def s3_target_for(selected: S3Configuration) -> BackupS3Target:
    """The target a run selected, or a refusal if the settings moved on since."""
    if s3_configuration() != selected:
        raise RuntimeError("backup_target_changed")
    target = configured_s3_target()
    if target is None or target.signature != _backup_s3_signature(selected):
        raise RuntimeError("backup_target_unavailable")
    return target


def s3_key(archive_name: str) -> str:
    """Where the bucket keeps a new archive."""
    return f"{_KEY_PREFIX}{archive_name}"


def source_reference(
    *, location: str, namespace: str | None, path: str, provider_ref: str | None = None
) -> str:
    """Opaque, stable locator identity (never contains credentials)."""
    raw = f"{provider_ref or ''}\x1f{location}\x1f{namespace or ''}\x1f{path}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def s3_key_prefix(key: str) -> str | None:
    """The reserved prefix an S3 key is under, or ``None`` when it is elsewhere."""
    for prefix in _KEY_PREFIXES:
        if key.startswith(prefix):
            return prefix
    return None


def _s3_object_kwargs(
    *, bucket: str, key: str, row: OwnedStorageObject, delete: bool = False
) -> dict[str, str]:
    """Build an immutable S3 locator proof for HEAD/GET/DELETE.

    Version ids are stronger than ETags and must be used whenever present. An
    unversioned object is only safe when the provider gave us an ETag that can
    be sent as a conditional request.  In particular, never perform an
    unconditional delete after a check-then-delete race.
    """
    kwargs: dict[str, str] = {"Bucket": bucket, "Key": key}
    if row.version_id and row.version_id != "null":
        kwargs["VersionId"] = row.version_id
    elif row.etag:
        kwargs["IfMatch"] = row.etag
    else:
        # Reads are destructive in practice too: downloading an object that
        # cannot be bound to an immutable locator can restore the wrong bytes.
        # Require a VersionId or conditional ETag for every remote operation,
        # not only DELETE.
        raise BackupOwnershipError("backup_remote_identity_unavailable")
    return kwargs


def require_owned_identity(response: dict, row: OwnedStorageObject) -> None:
    """Require a response to describe the exact object selected by the ledger."""
    if (
        row.size_bytes is not None
        and int(response.get("ContentLength", -1)) != row.size_bytes
    ):
        raise BackupOwnershipError("backup_remote_size_changed")
    if row.etag is not None and str(response.get("ETag", "")) != row.etag:
        raise BackupOwnershipError("backup_remote_etag_changed")
    if (
        row.version_id is not None
        and str(response.get("VersionId", "")) != row.version_id
    ):
        raise BackupOwnershipError("backup_remote_version_changed")


def _s3_identity_kwargs(*, bucket: str, key: str, response: dict) -> dict[str, str]:
    """Build a conditional locator from a just-captured S3 identity."""
    version_id = response.get("VersionId")
    etag = response.get("ETag")
    if version_id and version_id != "null":
        return {"Bucket": bucket, "Key": key, "VersionId": str(version_id)}
    if etag:
        return {"Bucket": bucket, "Key": key, "IfMatch": str(etag)}
    raise BackupOwnershipError("backup_remote_identity_unavailable")


def require_unchanged_object(actual: dict, observed: dict) -> None:
    """Require a download to be the object observed before it, whole."""
    _require_remote_identity(actual)
    if int(actual.get("ContentLength", -1)) != int(observed.get("ContentLength", -1)):
        raise RuntimeError("backup_remote_changed")
    _assert_same_s3_identity(actual, observed)


def _assert_same_s3_identity(actual: dict, expected: dict) -> None:
    """Require both identity components returned by a proof to be preserved."""
    _require_remote_identity(expected)
    _require_remote_identity(actual)
    if actual.get("VersionId") != expected.get("VersionId"):
        raise BackupOwnershipError("backup_remote_version_changed")
    if actual.get("ETag") != expected.get("ETag"):
        raise BackupOwnershipError("backup_remote_etag_changed")


def _require_remote_identity(response: dict) -> None:
    if not response.get("VersionId") and not response.get("ETag"):
        raise RuntimeError("backup_remote_identity_unavailable")


def configured_backup_storage_targets():
    """Describe configured backup destinations without exposing clients or secrets."""
    from app.modules.backups.backup_destination import configured_destinations

    targets = []
    legacy = configured_s3_target()
    if legacy is not None:
        targets.append(("backup", "S3 backup", legacy.storage_target))
    targets.extend(
        ("backup", destination.name, destination.backend.storage_target)
        for destination in configured_destinations()
    )
    return targets
