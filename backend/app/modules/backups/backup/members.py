"""Which stored files belong in a backup, and the manifest that declares them."""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from sqlmodel import Session, create_engine

from app.core.config import settings
from app.modules.backups.backup import archive_format
from app.modules.storage.storage_backend.runtime import get_backend
from app.modules.storage.storage_utils import ownership_snapshot

ManifestEntry = dict[str, str | int]


@dataclass(frozen=True)
class OwnedMember:
    """One stored file, with what the captured database recorded about it.

    A rebuildable file may be absent. Any other must be there.
    """

    key: str
    rebuildable: bool
    expected_size: int | None
    expected_sha256: str | None


@dataclass(frozen=True)
class ComposedManifest:
    content: bytes
    payload_bytes: int


def owned_members(snapshot_path: Path) -> list[OwnedMember]:
    """Select the Vault-owned files named by the database that is backed up.

    Every entry of the snapshot's ``derived`` group is a rebuildable projection,
    including immutable thumbnail generations and the superseded compatibility
    address. Classify by ownership group instead of maintaining a second list of
    resource-type strings that drifts when a derivative is added. A key also
    claimed by a primary/embedded resource remains mandatory.
    """
    engine = create_engine(f"sqlite:///{snapshot_path}")
    try:
        with Session(engine) as session:
            owned = ownership_snapshot(session, discover=False)
    finally:
        engine.dispose()
    external_keys = {blob.key for blob in owned.external}
    required_keys = {blob.key for blob in [*owned.primary, *owned.embedded]}
    selected: dict[str, OwnedMember] = {}
    for blob in [
        *[blob for blob in owned.primary if blob.key not in external_keys],
        *owned.derived,
        *owned.embedded,
    ]:
        if blob.key in selected:
            continue
        archive_format.require_restorable_key(blob.key)
        selected[blob.key] = OwnedMember(
            key=blob.key,
            rebuildable=blob.key not in required_keys,
            expected_size=blob.expected_size,
            expected_sha256=blob.expected_sha256,
        )
    return list(selected.values())


def manifest_entry(member: str, key: str, *, size: int, sha256: str) -> ManifestEntry:
    """Declare one member with v3 evidence.

    ``provider`` is retained for v2 readers. The explicit provider/transport pair
    is the v3 identity and prevents a generic backend name from hiding a changed
    remote configuration.
    """
    backend = get_backend()
    provider_id, transport = _storage_identity()
    return {
        "member": member,
        "arc": member,
        "key": key,
        "provider": backend.backend_name,
        "provider_id": provider_id,
        "transport": transport,
        "namespace": backend.namespace_for(key),
        "size": size,
        "sha256": sha256,
    }


def compose_manifest(
    *,
    created_at: datetime,
    database: Path,
    entries: list[ManifestEntry],
    ledger: dict[str, int | str] | None,
) -> ComposedManifest:
    from app.modules.storage.migration_identity import namespace_ref

    backend = get_backend()
    provider_id, transport = _storage_identity()
    namespaces = sorted({str(entry["namespace"]) for entry in entries})
    database_size = database.stat().st_size
    payload_bytes = database_size + sum(int(entry["size"]) for entry in entries)
    if ledger is not None:
        payload_bytes += int(ledger["size"])
    manifest: dict[str, object] = {
        "version": archive_format.MANIFEST_VERSION,
        "created_at": created_at.isoformat(),
        "app_version": settings.app_version,
        "storage_backend": settings.storage_backend,
        "vault_target_ref": namespace_ref(backend)
        if backend.storage_target is not None
        else None,
        "provider_id": provider_id,
        "transport": transport,
        "namespace": namespaces[0] if len(namespaces) == 1 else None,
        "namespaces": namespaces,
        "file_count": len(entries),
        "total_size_bytes": payload_bytes,
        "database": {
            "size": database_size,
            "sha256": archive_format.sha256_path(database),
        },
        "files": entries,
    }
    if ledger is not None:
        manifest["analytics_telemetry"] = ledger
    return ComposedManifest(
        json.dumps(manifest, indent=2).encode("utf-8"), payload_bytes
    )


def _storage_identity() -> tuple[str, str]:
    backend = get_backend()
    return (
        str(getattr(backend, "provider_id", backend.backend_name)),
        str(getattr(backend, "transport", backend.backend_name)),
    )
