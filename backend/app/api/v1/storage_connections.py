"""Reusable encrypted connection profiles for remote storage."""

from __future__ import annotations

import json

from fastapi import APIRouter, Depends, HTTPException, Response, status
from pydantic import BaseModel, ConfigDict, Field
from sqlmodel import Session, select

from app.api.edit_preconditions import edit_precondition
from app.core.security import allow_mcp_administration, require_superuser
from app.db.models import (
    BackupDestinationResult,
    ExternalLibrary,
    LibrarySourceKind,
    OwnedStorageObject,
    RusticRepository,
    StorageConnection,
    StorageConnectionPurpose,
    User,
)
from app.db.session import get_session
from app.modules.backups.backup_destination import (
    BackupDestinationError,
    destination_from_connection,
)
from app.modules.sources.contracts import LibrarySourceError
from app.modules.sources.library_source import (
    source_from_connection,
)
from app.modules.storage import connection_edits
from app.modules.storage.access_errors import raise_storage_access_error
from app.modules.storage.storage_backend.contracts import StorageConfigurationError
from app.modules.storage.storage_connections import (
    StorageConnectionConfigError,
    connection_target_signature,
    connection_transport,
    serialize_connection_config,
)
from app.modules.storage.storage_operations import (
    OperationResult,
    UseAvailability,
    source_operations,
    use_availability,
)
from app.modules.storage.storage_providers import provider_secret_fields
from app.schemas.editing import EditingBase, EditPrecondition

router = APIRouter(
    prefix="/storage-connections",
    tags=["storage-connections"],
    dependencies=[Depends(require_superuser)],
)


class StorageConnectionCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=128)
    kind: LibrarySourceKind
    purpose: StorageConnectionPurpose = StorageConnectionPurpose.LIBRARY
    configuration: dict[str, object]
    secrets: dict[str, str] = Field(default_factory=dict)


class StorageConnectionRead(EditingBase):
    id: int
    name: str
    kind: LibrarySourceKind
    purpose: StorageConnectionPurpose
    configuration: dict[str, object]
    secret_fields_set: list[str]
    enabled: bool
    manual_backup_enabled: bool
    automatic_backup_enabled: bool
    uses: dict[str, UseAvailability] = Field(default_factory=dict)
    source_operations: dict[str, OperationResult] = Field(default_factory=dict)


class StorageConnectionUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str | None = Field(default=None, min_length=1, max_length=128)
    configuration: dict[str, object] | None = None
    secrets: dict[str, str] | None = None
    enabled: bool | None = None
    purpose: StorageConnectionPurpose | None = None
    manual_backup_enabled: bool | None = None
    automatic_backup_enabled: bool | None = None


def _validated(
    kind: LibrarySourceKind,
    configuration: dict[str, object],
    secrets: dict[str, str],
) -> tuple[dict[str, object], dict[str, str]]:
    allowed_secrets = provider_secret_fields(kind.value)
    if set(secrets) - allowed_secrets or set(configuration) & allowed_secrets:
        raise HTTPException(status_code=400, detail="storage_connection_secret_invalid")
    try:
        return serialize_connection_config(kind, configuration, secrets)
    except StorageConnectionConfigError as exc:
        raise HTTPException(
            status_code=400, detail="storage_connection_invalid"
        ) from exc


def _read(row: StorageConnection) -> StorageConnectionRead:
    assert row.id is not None
    configuration = {
        key: value
        for key, value in json.loads(row.config_json or "{}").items()
        if key not in provider_secret_fields(row.kind.value)
    }
    secret_fields = sorted(json.loads(row.secret_json or "{}"))
    return StorageConnectionRead(
        **connection_edits.connection_base(row).model_dump(),
        id=row.id,
        name=row.name,
        kind=row.kind,
        purpose=row.purpose,
        configuration=configuration,
        secret_fields_set=secret_fields,
        enabled=row.enabled,
        manual_backup_enabled=row.manual_backup_enabled,
        automatic_backup_enabled=row.automatic_backup_enabled,
        uses={
            use: use_availability(row.kind.value, use) for use in ("library", "backup")
        },
        source_operations=source_operations(),
    )


@router.get("", response_model=list[StorageConnectionRead])
@allow_mcp_administration
def list_connections(
    session: Session = Depends(get_session),
) -> list[StorageConnectionRead]:
    rows = session.exec(
        select(StorageConnection).order_by(StorageConnection.name.asc())  # type: ignore[attr-defined]
    ).all()
    return [_read(row) for row in rows]


@router.post("", response_model=StorageConnectionRead, status_code=201)
@allow_mcp_administration
def create_connection(
    body: StorageConnectionCreate, session: Session = Depends(get_session)
) -> StorageConnectionRead:
    if (
        session.exec(
            select(StorageConnection.id).where(
                StorageConnection.name == body.name.strip()
            )
        ).first()
        is not None
    ):
        raise HTTPException(status_code=409, detail="storage_connection_name_in_use")
    configuration, secrets = _validated(body.kind, body.configuration, body.secrets)
    row = StorageConnection(
        name=body.name.strip(),
        kind=body.kind,
        purpose=body.purpose,
        config_json=json.dumps(configuration, sort_keys=True),
        secret_json=json.dumps(secrets, sort_keys=True),
    )
    session.add(row)
    session.commit()
    session.refresh(row)
    return _read(row)


@router.post("/{connection_id}/probe")
@allow_mcp_administration
def probe_connection(
    connection_id: int, session: Session = Depends(get_session)
) -> dict[str, object]:
    row = session.get(StorageConnection, connection_id)
    if row is None:
        raise HTTPException(status_code=404, detail="storage_connection_not_found")
    try:
        if row.purpose is StorageConnectionPurpose.BACKUP:
            return destination_from_connection(row).probe()
        library_sample_count = source_from_connection(row, scan_limits=True).probe()
        if row.purpose is StorageConnectionPurpose.BOTH:
            try:
                result = destination_from_connection(row).probe()
            except (BackupDestinationError, StorageConfigurationError) as exc:
                raise_storage_access_error(exc)
                raise HTTPException(
                    status_code=409, detail="storage_connection_backup_probe_failed"
                ) from exc
            result["library_sample_count"] = library_sample_count
            return result
        if row.purpose is not StorageConnectionPurpose.LIBRARY:
            raise ValueError("storage_connection_purpose_invalid")
    except (
        BackupDestinationError,
        LibrarySourceError,
        StorageConfigurationError,
    ) as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return {
        "ok": True,
        "sample_count": library_sample_count,
        "endpoint_proven": {"listing": True, "read": False},
    }


def _stored_target(
    kind: LibrarySourceKind,
    configuration: dict[str, object],
    secrets: dict[str, str],
    *,
    entered: dict[str, str],
) -> dict[str, object]:
    """Where the stored profile points.

    The entered secrets complete it only if a restore took the ones it needs. A profile
    that signs in with a mounted key file stores none, and is complete already.
    """
    try:
        return connection_target_signature(kind, configuration, secrets)
    except StorageConnectionConfigError, ValueError:
        if secrets:
            raise
        return connection_target_signature(kind, configuration, entered)


@router.patch("/{connection_id}", response_model=StorageConnectionRead)
@allow_mcp_administration
def update_connection(
    connection_id: int,
    body: StorageConnectionUpdate,
    response: Response,
    session: Session = Depends(get_session),
    actor: User = Depends(require_superuser),
    precondition: EditPrecondition = Depends(edit_precondition),
) -> StorageConnectionRead:
    row = session.get(StorageConnection, connection_id)
    if row is None:
        raise HTTPException(status_code=404, detail="storage_connection_not_found")
    connection_edits.claim_connection(session, actor, row, precondition)
    if all(
        value is None
        for value in (
            body.name,
            body.configuration,
            body.secrets,
            body.enabled,
            body.purpose,
            body.manual_backup_enabled,
            body.automatic_backup_enabled,
        )
    ):
        raise HTTPException(status_code=400, detail="storage_connection_update_empty")
    if body.name is not None:
        name = body.name.strip()
        if not name:
            raise HTTPException(status_code=400, detail="storage_connection_invalid")
        duplicate = session.exec(
            select(StorageConnection.id).where(
                StorageConnection.name == name, StorageConnection.id != row.id
            )
        ).first()
        if duplicate is not None:
            raise HTTPException(
                status_code=409, detail="storage_connection_name_in_use"
            )
        row.name = name
    if body.configuration is not None or body.secrets is not None:
        old_configuration = {
            key: value
            for key, value in json.loads(row.config_json or "{}").items()
            if key not in provider_secret_fields(row.kind.value)
        }
        old_secrets = json.loads(row.secret_json or "{}")
        configuration, secrets = _validated(
            row.kind,
            {**old_configuration, **(body.configuration or {})},
            {**old_secrets, **(body.secrets or {})},
        )
        try:
            changed = _stored_target(
                row.kind, old_configuration, old_secrets, entered=secrets
            ) != connection_target_signature(row.kind, configuration, secrets)
        except StorageConnectionConfigError, ValueError:
            # An invalid historical profile cannot prove that an edit retains its
            # target. It can still be repaired when no dependent data exists.
            changed = True
        if (
            connection_transport(row.kind).secrets_select_account
            and old_secrets
            and secrets != old_secrets
        ):
            # Refresh credentials can select another account. Until the
            # account identity is proven, an existing dependency prevents that
            # ambiguity.
            changed = True
        if changed and _has_target_dependencies(row, session):
            raise HTTPException(
                status_code=409, detail="storage_connection_target_in_use"
            )
        row.config_json = json.dumps(configuration, sort_keys=True)
        row.secret_json = json.dumps(secrets, sort_keys=True)
    if body.purpose is not None and body.purpose != row.purpose:
        _assert_removed_uses_are_free(row, body.purpose, session)
        row.purpose = body.purpose
    if body.enabled is not None:
        if row.enabled and not body.enabled and _has_repositories(row, session):
            raise HTTPException(status_code=409, detail="storage_connection_in_use")
        row.enabled = body.enabled
    if body.manual_backup_enabled is not None:
        row.manual_backup_enabled = body.manual_backup_enabled
    if body.automatic_backup_enabled is not None:
        row.automatic_backup_enabled = body.automatic_backup_enabled
    session.add(row)
    session.flush()
    session.refresh(row)
    receipt = _read(row)
    session.commit()
    response.headers["ETag"] = (
        f'"storage-connection-{row.id}-e{receipt.edit_epoch}-v{receipt.edit_version}"'
    )
    return receipt


@router.delete("/{connection_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_connection(
    connection_id: int, session: Session = Depends(get_session)
) -> Response:
    row = session.get(StorageConnection, connection_id)
    if row is None:
        raise HTTPException(status_code=404, detail="storage_connection_not_found")
    if _has_library_references(row, session):
        raise HTTPException(status_code=409, detail="storage_connection_in_use")
    if _has_repositories(row, session) or _has_backup_objects(row, session):
        raise HTTPException(status_code=409, detail="storage_connection_in_use")
    session.delete(row)
    session.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


def _has_library_references(row: StorageConnection, session: Session) -> bool:
    if row.id is None or not row.purpose.allows(StorageConnectionPurpose.LIBRARY):
        return False
    return (
        session.exec(
            select(ExternalLibrary.id).where(ExternalLibrary.connection_id == row.id)
        ).first()
        is not None
    )


def _has_repositories(row: StorageConnection, session: Session) -> bool:
    return (
        session.exec(
            select(RusticRepository.id).where(RusticRepository.connection_id == row.id)
        ).first()
        is not None
    )


def _has_backup_objects(row: StorageConnection, session: Session) -> bool:
    """Whether a receipt still depends on this profile.

    The exact target cannot be resolved without its transport, which the lite
    image omits. Any receipt of the same kind then counts as a dependency.
    """
    if not row.purpose.allows(StorageConnectionPurpose.BACKUP):
        return False
    try:
        destination = destination_from_connection(row, require_enabled=False)
    except BackupDestinationError, StorageConfigurationError, ValueError:
        receipts = select(OwnedStorageObject.id).where(
            OwnedStorageObject.backend == f"backup-opendal-{row.kind.value}"
        )
    else:
        receipts = select(OwnedStorageObject.id).where(
            OwnedStorageObject.backend == destination.backend.backend_name,
            OwnedStorageObject.namespace == destination.namespace,
            OwnedStorageObject.provider_ref == destination.provider_ref,
        )
    return session.exec(receipts).first() is not None


def _assert_removed_uses_are_free(
    row: StorageConnection,
    next_purpose: StorageConnectionPurpose,
    session: Session,
) -> None:
    if (
        row.purpose.allows(StorageConnectionPurpose.LIBRARY)
        and not next_purpose.allows(StorageConnectionPurpose.LIBRARY)
        and _has_library_references(row, session)
    ):
        raise HTTPException(status_code=409, detail="storage_connection_in_use")
    if (
        row.purpose.allows(StorageConnectionPurpose.BACKUP)
        and not next_purpose.allows(StorageConnectionPurpose.BACKUP)
        and (_has_repositories(row, session) or _has_backup_objects(row, session))
    ):
        raise HTTPException(status_code=409, detail="storage_connection_in_use")


def _has_target_dependencies(row: StorageConnection, session: Session) -> bool:
    if (
        session.exec(
            select(ExternalLibrary.id).where(ExternalLibrary.connection_id == row.id)
        ).first()
        is not None
    ):
        return True
    if (
        session.exec(
            select(BackupDestinationResult.id).where(
                BackupDestinationResult.connection_id == row.id
            )
        ).first()
        is not None
    ):
        return True
    return _has_repositories(row, session) or _has_backup_objects(row, session)
