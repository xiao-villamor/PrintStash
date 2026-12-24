"""Administrative connection lifecycle and authorization-bound test results."""

from datetime import timedelta
from typing import Literal
from uuid import UUID

from sqlalchemy import delete, insert, update
from sqlmodel import Session, col, select

from app.core.errors import ErrorKind, OperationError
from app.core.time import ensure_utc, utcnow
from app.db.models import JobKind, User
from app.db.models.energy import (
    EnergyBinding,
    EnergyConnection,
    EnergyCredential,
    EnergyHealth,
    EnergyProvider,
    EnergyWork,
    Quantity,
)
from app.db.scopes import live
from app.db.transactions import begin_write
from app.modules.work import service
from app.modules.work.submission import nudge_after_commit
from app.schemas.energy import (
    ConnectionCreate,
    ConnectionPage,
    ConnectionPatch,
    ConnectionRead,
    ProbeAccepted,
    ProbeEvidence,
    ProbeRead,
    ProbeRequest,
)

Action = Literal["pause", "resume", "retire"]


def require_admin(session: Session, actor: User) -> int:
    begin_write(session, immediate=True)
    identity = session.exec(
        select(col(User.id))
        .where(
            User.id == actor.id,
            User.is_superuser,
            User.is_active,
            live(User),
        )
        .with_for_update()
    ).first()
    if identity is None:
        raise OperationError("admin_required", kind=ErrorKind.FORBIDDEN)
    return identity


def page(session: Session, cursor: int, limit: int) -> ConnectionPage:
    rows = session.exec(
        select(EnergyConnection)
        .where(col(EnergyConnection.id) > cursor)
        .order_by(col(EnergyConnection.id))
        .limit(limit + 1)
    ).all()
    return ConnectionPage(
        items=[ConnectionRead.model_validate(row) for row in rows[:limit]],
        next_cursor=rows[limit - 1].id if len(rows) > limit else None,
    )


def connection(
    session: Session, connection_id: int, version: int | None = None
) -> EnergyConnection:
    row = session.get(
        EnergyConnection,
        connection_id,
        with_for_update=version is not None,
        populate_existing=True,
    )
    if row is None:
        raise OperationError("energy_connection_not_found", kind=ErrorKind.NOT_FOUND)
    if version is not None and (
        row.version != version or row.health == EnergyHealth.RETIRED
    ):
        raise OperationError("energy_connection_changed", kind=ErrorKind.CONFLICT)
    return row


def create(session: Session, actor: User, payload: ConnectionCreate) -> ConnectionRead:
    actor_id = require_admin(session, actor)
    row = EnergyConnection(
        name=payload.name,
        provider=payload.provider,
        allow_http=payload.allow_http,
        created_by=actor_id,
    )
    session.add(row)
    session.flush()
    assert row.id is not None
    session.add(
        EnergyCredential(
            connection_id=row.id,
            endpoint=payload.endpoint,
            username=payload.username.get_secret_value() if payload.username else None,
            token=payload.token.get_secret_value() if payload.token else None,
        )
    )
    result = ConnectionRead.model_validate(row)
    session.commit()
    return result


def _withdraw(session: Session, connection_id: int) -> None:
    session.execute(
        update(EnergyBinding)
        .where(
            col(EnergyBinding.connection_id) == connection_id,
            col(EnergyBinding.ended_at).is_(None),
        )
        .values(ended_at=utcnow(), health=EnergyHealth.PAUSED)
    )
    session.execute(
        update(EnergyWork)
        .where(
            col(EnergyWork.connection_id) == connection_id,
            col(EnergyWork.due_at).is_not(None),
        )
        .values(due_at=None, lease_id=None, health=EnergyHealth.PAUSED)
    )


def change(
    session: Session, actor: User, connection_id: int, version: int, action: Action
) -> ConnectionRead:
    require_admin(session, actor)
    row = connection(session, connection_id, version)
    if action == "resume":
        if row.health != EnergyHealth.PAUSED:
            raise OperationError("energy_not_paused", kind=ErrorKind.CONFLICT)
        row.health = EnergyHealth.DRAFT
    else:
        _withdraw(session, connection_id)
        row.health = EnergyHealth.PAUSED if action == "pause" else EnergyHealth.RETIRED
        if action == "retire":
            # A restore without a key must still be able to erase an unreadable secret.
            session.execute(
                delete(EnergyCredential).where(
                    col(EnergyCredential.connection_id) == connection_id
                )
            )
    row.version += 1
    row.updated_at = utcnow()
    row.error_code = None
    result = ConnectionRead.model_validate(row)
    session.commit()
    return result


def _replace_credential(
    session: Session, connection_id: int, values: dict[str, str | None]
) -> None:
    """Rotate a credential, or enter one that a restore had to drop.

    Never loads the stored row: a lost key must not prevent its replacement.
    """
    rotated = session.connection().execute(
        update(EnergyCredential)
        .where(col(EnergyCredential.connection_id) == connection_id)
        .values(**values)
    )
    if rotated.rowcount:
        return
    if values.get("endpoint") is None:
        raise OperationError(
            "energy_credentials_unavailable", kind=ErrorKind.UNPROCESSABLE
        )
    session.execute(
        insert(EnergyCredential).values(connection_id=connection_id, **values)
    )


def edit(
    session: Session, actor: User, connection_id: int, payload: ConnectionPatch
) -> ConnectionRead:
    require_admin(session, actor)
    row = connection(session, connection_id, payload.version)
    row.version += 1
    row.updated_at = utcnow()
    if payload.name is not None:
        row.name = payload.name
    rotate = "token" in payload.model_fields_set
    if rotate:
        if payload.token is None and row.provider == EnergyProvider.HOME_ASSISTANT:
            raise OperationError("energy_token_required", kind=ErrorKind.UNPROCESSABLE)
        try:
            payload.validate_provider(row.provider, payload.endpoint)
        except ValueError as exc:
            raise OperationError(
                "energy_invalid_credential", kind=ErrorKind.UNPROCESSABLE
            ) from exc
        values = {
            "token": payload.token.get_secret_value() if payload.token else None,
            "username": payload.username.get_secret_value()
            if payload.username
            else None,
        }
        if payload.endpoint is not None:
            _withdraw(session, connection_id)
            values["endpoint"] = payload.endpoint
            row.allow_http = payload.allow_http
            row.last_success = None
        _replace_credential(session, connection_id, values)
        row.error_code = None
        if row.health != EnergyHealth.PAUSED:
            row.health = EnergyHealth.DRAFT
    if payload.endpoint is None:
        # Fence any in-flight call against the new credential revision. Closed
        # bindings and previous probes deliberately keep their original version.
        active = select(col(EnergyBinding.id)).where(
            EnergyBinding.connection_id == connection_id,
            col(EnergyBinding.ended_at).is_(None),
        )
        session.execute(
            update(EnergyBinding)
            .where(col(EnergyBinding.id).in_(active))
            .values(connection_version=row.version)
        )
        session.execute(
            update(EnergyWork)
            .where(col(EnergyWork.binding_id).in_(active))
            .values(connection_version=row.version, lease_id=None, due_at=utcnow())
        )
        nudge_after_commit(session, JobKind.PRINTING_ENERGY)
    result = ConnectionRead.model_validate(row)
    session.commit()
    return result


def queue_probe(
    session: Session, actor: User, connection_id: int, payload: ProbeRequest
) -> ProbeAccepted:
    actor_id = require_admin(session, actor)
    row = connection(session, connection_id, payload.version)
    if row.health == EnergyHealth.PAUSED:
        raise OperationError("energy_paused", kind=ErrorKind.CONFLICT)
    if (row.provider == EnergyProvider.SHELLY) != (payload.output is not None) or (
        row.provider == EnergyProvider.TASMOTA
    ) != (payload.topic is not None):
        raise OperationError("energy_invalid_channel", kind=ErrorKind.UNPROCESSABLE)
    now = utcnow()
    expires = now + timedelta(minutes=5)
    item = EnergyWork(
        connection_id=connection_id,
        actor_id=actor_id,
        connection_version=row.version,
        expires_at=expires,
        selection=payload.model_dump(mode="json"),
    )
    session.add(item)
    job_id = service.request(
        session,
        definition=JobKind.PRINTING_ENERGY,
        subject_key=f"energy/{item.id}",
        owner_user_id=actor_id,
    )
    nudge_after_commit(session, JobKind.PRINTING_ENERGY)
    session.commit()
    return ProbeAccepted(job_id=job_id, probe_id=item.id, expires_at=expires)


def probe(
    session: Session, actor: User, probe_id: UUID, connection_id: int | None = None
) -> EnergyWork:
    item = session.get(EnergyWork, probe_id)
    if (
        item is None
        or item.binding_id is not None
        or not actor.is_superuser
        or item.actor_id != actor.id
        or (connection_id is not None and connection_id != item.connection_id)
    ):
        raise OperationError("energy_probe_not_found", kind=ErrorKind.NOT_FOUND)
    if item.expires_at is None or ensure_utc(item.expires_at) <= utcnow():
        raise OperationError("energy_probe_expired", kind=ErrorKind.CONFLICT)
    return item


def probe_result(item: EnergyWork) -> ProbeRead:
    assert item.expires_at is not None
    evidence = (
        ProbeEvidence.model_validate(item.result)
        if item.result
        else ProbeEvidence(sensors=[])
    )
    selection = ProbeRequest.model_validate(item.selection)
    selected = {
        quantity: entity
        for quantity, entity in (
            (Quantity.ENERGY, selection.energy_entity),
            (Quantity.POWER, selection.power_entity),
        )
        if entity is not None
    }
    observed = {sensor.quantity: sensor.entity_id for sensor in evidence.sensors}
    matches = len(observed) == len(evidence.sensors) and (
        selection.output is not None
        or (selection.topic is not None and set(observed.values()) == {selection.topic})
        or observed == selected
    )
    return ProbeRead(
        probe_id=item.id,
        expires_at=item.expires_at,
        health=item.health,
        error_code=item.error_code,
        sensors=evidence.sensors,
        bindable=bool(
            item.health == EnergyHealth.CONNECTED
            and matches
            and evidence.fingerprint
            and evidence.sensors
            and selection.physical_id
            and (
                selection.energy_entity
                or selection.power_entity
                or selection.topic is not None
                or selection.output is not None
            )
        ),
    )
