"""Commands and reads over locally kept rolls.

A balance changes only together with its movement, in one transaction. The
movement carries the caller's operation ID, so a repeated request finds its own
earlier effect and returns the roll as it is now.
"""

from collections.abc import Generator
from contextlib import contextmanager
from decimal import Decimal
from hashlib import sha256
from itertools import batched
from uuid import UUID, uuid4

from sqlmodel import Session, col, select

from app.core.errors import ErrorKind, OperationError
from app.core.time import ensure_utc
from app.db.models import (
    LocalManufacturer,
    LocalSpool,
    LocalSpoolMovement,
    PrintJob,
    SpoolMovementKind,
    SystemConfig,
    User,
)
from app.db.models.local_spools import InventoryField
from app.db.stored_ids import stored_id
from app.db.transactions import begin_write, rollback_on_failure
from app.modules.printing import print_spools, spoolman_editing
from app.modules.printing.spool_consumption_admin import require_current_admin
from app.modules.printing.spool_inventory import compat, ledger, migration, source
from app.schemas.spool_compat import LengthUse, SpoolRecord, WeightUse
from app.schemas.spool_inventory import (
    MAX_GRAMS,
    CustomFields,
    FieldDefinitionCreate,
    FieldDefinitionRead,
    InventoryRead,
    InventorySource,
    LocalPrintUsage,
    LocalSpoolRead,
    ManufacturerCreate,
    ManufacturerRead,
    ManufacturerUpdate,
    SpoolCreate,
    SpoolMovementRead,
    SpoolSpecifications,
    SpoolUpdate,
    SpoolWeigh,
)
from app.schemas.spoolman_snapshot import ImportPreview, ImportReceipt, SpoolmanSnapshot

OPENING_REASON = "Opening balance"
_MG_PER_GRAM = 1000


def _milligrams(grams: Decimal) -> int:
    return int(grams * _MG_PER_GRAM)


def _tare_milligrams(grams: Decimal | None) -> int | None:
    return None if grams is None else _milligrams(grams)


def _grams(milligrams: int) -> float:
    return milligrams / _MG_PER_GRAM


def _read(spool: LocalSpool, in_progress_g: float | None = None) -> LocalSpoolRead:
    identity = f"local-spool:{stored_id(spool)}:{ensure_utc(spool.created_at).isoformat(timespec='microseconds')}"
    specs = (
        SpoolSpecifications.model_validate(spool.specifications)
        if spool.specifications is not None
        else None
    )
    return LocalSpoolRead(
        pending_nfc_uid=spool.pending_nfc_uid,
        nfc_uid=spool.nfc_uid,
        in_progress_g=in_progress_g,
        specifications=specs,
        remaining_m=specs.length_m(_grams(spool.remaining_mg)) if specs else None,
        label_ref=sha256(identity.encode()).hexdigest()[:32],
        id=stored_id(spool),
        revision=spool.revision,
        name=spool.name,
        material=spool.material,
        color_hex=spool.color_hex,
        vendor=spool.vendor,
        location=spool.location,
        tare_g=None if spool.tare_mg is None else _grams(spool.tare_mg),
        initial_g=_grams(spool.initial_mg),
        remaining_g=_grams(spool.remaining_mg),
        archived=spool.archived,
    )


def inventory(session: Session) -> InventoryRead:
    config = session.get(SystemConfig, 1, populate_existing=True)
    spools = session.exec(
        select(LocalSpool).order_by(
            col(LocalSpool.archived), col(LocalSpool.name), col(LocalSpool.id)
        )
    ).all()
    active = ledger.active_usage(session)
    return InventoryRead(
        source=source.selected(config),
        field_definitions=[
            FieldDefinitionRead.model_validate(row, from_attributes=True)
            for row in session.exec(
                select(InventoryField).order_by(col(InventoryField.name_key))
            )
        ],
        manufacturers=[
            _manufacturer(row)
            for row in session.exec(
                select(LocalManufacturer).order_by(col(LocalManufacturer.name_key))
            )
        ],
        spools=[_read(spool, active.get(stored_id(spool))) for spool in spools],
    )


def history(
    session: Session, spool_id: int, *, before: int | None, limit: int
) -> list[SpoolMovementRead]:
    """Newest movement first; ``before`` continues below an already read one."""
    if session.get(LocalSpool, spool_id) is None:
        raise OperationError("spool_not_found", kind=ErrorKind.NOT_FOUND)
    statement = (
        select(LocalSpoolMovement)
        .where(col(LocalSpoolMovement.spool_id) == spool_id)
        .order_by(col(LocalSpoolMovement.id).desc())
        .limit(limit)
    )
    if before is not None:
        statement = statement.where(col(LocalSpoolMovement.id) < before)
    return [
        SpoolMovementRead(
            id=stored_id(movement),
            kind=movement.kind,
            delta_g=_grams(movement.delta_mg),
            balance_g=_grams(movement.balance_mg),
            reason=movement.reason,
            created_at=movement.created_at,
        )
        for movement in session.exec(statement)
    ]


@contextmanager
def _command(
    session: Session, actor: User, *, switching: bool = False
) -> Generator[SystemConfig]:
    """Hold the inventory lock under current authority; commit on success."""
    actor_id, auth_version = stored_id(actor), actor.auth_version
    with rollback_on_failure(session):
        begin_write(session, immediate=True)
        if switching:
            migration.lock_assignments(session)
        config = source.lock(session)
        require_current_admin(session, actor_id, auth_version, lock=True)
        yield config
        session.commit()


def _digest(target: str, payload: SpoolCreate | SpoolWeigh) -> str:
    excluded = (
        {"specifications"}
        if isinstance(payload, SpoolCreate) and payload.specifications is None
        else set()
    )
    return sha256(
        f"{target}:{payload.model_dump_json(exclude=excluded)}".encode()
    ).hexdigest()


def _earlier_result(
    session: Session, operation_id: UUID, digest: str, *legacy: str
) -> LocalSpool | None:
    movement = session.exec(
        select(LocalSpoolMovement).where(
            col(LocalSpoolMovement.operation_id) == str(operation_id)
        )
    ).one_or_none()
    if movement is None:
        return None
    if movement.request_digest not in (digest, *legacy):
        raise OperationError("spool_operation_reused", kind=ErrorKind.CONFLICT)
    return session.get_one(LocalSpool, movement.spool_id, populate_existing=True)


def _at_revision(session: Session, spool_id: int, revision: int) -> LocalSpool:
    spool = session.get(LocalSpool, spool_id, populate_existing=True)
    if spool is None:
        raise OperationError("spool_not_found", kind=ErrorKind.NOT_FOUND)
    if spool.revision != revision:
        raise OperationError("spool_changed", kind=ErrorKind.CONFLICT)
    return spool


def create(session: Session, actor: User, payload: SpoolCreate) -> LocalSpoolRead:
    digest = _digest("create", payload)
    with _command(session, actor) as config:
        spool = _earlier_result(session, payload.operation_id, digest)
        if spool is None:
            source.activate_local(config)
            spool = _open(session, actor, payload, digest)
        result = _read(spool)
    return result


def _open(
    session: Session,
    actor: User,
    payload: SpoolCreate,
    digest: str,
    *,
    reason: str = OPENING_REASON,
) -> LocalSpool:
    remaining_mg = _milligrams(payload.remaining_g)
    spool = LocalSpool(
        name=payload.name,
        material=payload.material,
        color_hex=payload.color_hex,
        vendor=payload.vendor,
        location=payload.location,
        specifications=payload.specifications.model_dump(mode="json")
        if payload.specifications
        else None,
        tare_mg=_tare_milligrams(payload.tare_g),
        initial_mg=_milligrams(payload.initial_g),
        remaining_mg=remaining_mg,
    )
    session.add(spool)
    session.flush()
    ledger.mark_changed(session, spool, added=True)
    session.add(
        LocalSpoolMovement(
            spool_id=stored_id(spool),
            kind=SpoolMovementKind.OPENING,
            delta_mg=remaining_mg,
            balance_mg=remaining_mg,
            reason=reason,
            operation_id=str(payload.operation_id),
            request_digest=digest,
            actor_id=actor.id,
        )
    )
    return spool


def update(
    session: Session, actor: User, spool_id: int, payload: SpoolUpdate
) -> LocalSpoolRead:
    """Edit what describes a roll. An edit that changes nothing keeps its revision."""
    changes = payload.model_dump(
        mode="json", exclude_unset=True, exclude={"revision", "tare_g"}
    )
    if payload.specifications is not None:
        changes["specifications"] = payload.specifications.model_dump(mode="json")
    if "tare_g" in payload.model_fields_set:
        changes["tare_mg"] = _tare_milligrams(payload.tare_g)
    with _command(session, actor):
        spool = _at_revision(session, spool_id, payload.revision)
        if spool.pending_nfc_uid is not None and "nfc_uid" in payload.model_fields_set:
            if payload.nfc_uid is not None:
                if payload.nfc_uid != spool.pending_nfc_uid:
                    raise OperationError("spool_tag_mismatch", kind=ErrorKind.CONFLICT)
                duplicate = session.exec(
                    select(LocalSpool.id)
                    .where(
                        col(LocalSpool.pending_nfc_uid) == payload.nfc_uid,
                        col(LocalSpool.id) != spool_id,
                    )
                    .limit(1)
                ).first()
                if duplicate is not None:
                    raise OperationError("spool_tag_ambiguous", kind=ErrorKind.CONFLICT)
            changes["pending_nfc_uid"] = None
        if payload.nfc_uid is not None and payload.nfc_uid != spool.nfc_uid:
            owner = session.exec(
                select(LocalSpool.id).where(col(LocalSpool.nfc_uid) == payload.nfc_uid)
            ).one_or_none()
            if owner is not None:
                raise OperationError("spool_tag_in_use", kind=ErrorKind.CONFLICT)
        if any(getattr(spool, field) != value for field, value in changes.items()):
            ledger.mark_changed(session, spool)
            spool.sqlmodel_update(changes)
            spool.revision += 1
        result = _read(spool)
    return result


def weigh(
    session: Session, actor: User, spool_id: int, payload: SpoolWeigh
) -> LocalSpoolRead:
    digest = _digest(f"weigh:{spool_id}", payload)
    with _command(session, actor):
        spool = _earlier_result(session, payload.operation_id, digest)
        if spool is None:
            spool = _at_revision(session, spool_id, payload.revision)
            _stage_reading(session, actor, spool, payload, digest)
        result = _read(spool)
    return result


def _balance_after(spool: LocalSpool, payload: SpoolWeigh) -> int:
    measured_mg = _milligrams(payload.grams)
    match payload.kind:
        case SpoolMovementKind.NET:
            return measured_mg
        case SpoolMovementKind.GROSS:
            if spool.tare_mg is None:
                raise OperationError("spool_tare_unknown", kind=ErrorKind.UNPROCESSABLE)
            if measured_mg < spool.tare_mg:
                raise OperationError(
                    "spool_gross_below_tare", kind=ErrorKind.UNPROCESSABLE
                )
            return measured_mg - spool.tare_mg
        case SpoolMovementKind.ADJUST:
            balance_mg = spool.remaining_mg + measured_mg
            if balance_mg < 0:
                raise OperationError(
                    "spool_balance_negative", kind=ErrorKind.UNPROCESSABLE
                )
            if balance_mg > MAX_GRAMS * _MG_PER_GRAM:
                raise OperationError(
                    "spool_balance_too_large", kind=ErrorKind.UNPROCESSABLE
                )
            return balance_mg


def _stage_reading(
    session: Session, actor: User, spool: LocalSpool, payload: SpoolWeigh, digest: str
) -> None:
    if spool.archived:
        raise OperationError("spool_archived", kind=ErrorKind.CONFLICT)
    balance_mg = _balance_after(spool, payload)
    ledger.append_movement(
        session,
        spool,
        balance_mg,
        kind=payload.kind,
        reason=payload.reason,
        operation_id=str(payload.operation_id),
        digest=digest,
        actor_id=actor.id,
    )


def stage_print_usage(
    session: Session, actor: User, job: PrintJob, usage: LocalPrintUsage
) -> None:
    """Charge the exact roll revision in the print record's transaction."""
    job_id = stored_id(job)
    config = source.lock(session)
    require_current_admin(session, stored_id(actor), actor.auth_version, lock=True)
    spool = _at_revision(session, usage.spool_id, usage.revision)
    if not config.local_inventory_enabled or _read(spool).label_ref != usage.label_ref:
        raise OperationError("spool_changed", kind=ErrorKind.CONFLICT)
    reading = SpoolWeigh(
        revision=usage.revision,
        operation_id=uuid4(),
        kind=SpoolMovementKind.ADJUST,
        grams=-usage.grams,
        reason=f"Print #{job_id}",
    )
    _stage_reading(session, actor, spool, reading, _digest(f"print:{job_id}", reading))
    target = source.stock_target(*spoolman_editing.read(session))
    assert target is not None
    print_spools.stage_plan(
        session,
        job,
        print_spools.plan_from_legacy(stored_id(spool), spool.name, None),
        selection_target=print_spools.VerifiedSpoolTarget(target),
    )
    job.filament_used_g = float(usage.grams)
    job.filament_g_effective = job.filament_used_g


def _snapshot_digests(target: str, opening: SpoolCreate) -> tuple[str, ...]:
    """Only snapshots predating typed fields may match the text-only representation."""
    current = _digest(f"typed:{target}", opening)
    specs = opening.specifications
    if specs and specs.extra_types:
        legacy = specs.model_copy(update={"extra_types": {}})
        opening = opening.model_copy(update={"specifications": legacy})
    return current, _digest(target, opening)


def preview_snapshot(session: Session, snapshot: SpoolmanSnapshot) -> ImportPreview:
    openings = [(row, row.opening()) for row in snapshot.root]
    keys = [str(opening.operation_id) for _, opening in openings]
    previous = {
        key: digest
        for batch in batched(keys, 500, strict=False)
        for key, digest in session.exec(
            select(
                LocalSpoolMovement.operation_id, LocalSpoolMovement.request_digest
            ).where(col(LocalSpoolMovement.operation_id).in_(batch))
        )
    }
    new = unchanged = archived = active_mg = tag_hints = 0
    conflicts = []
    for row, opening in openings:
        digest = previous.get(str(opening.operation_id))
        if digest is None:
            new += 1
            if row.tag_hint() is not None:
                tag_hints += 1
            if row.archived:
                archived += 1
            else:
                active_mg += _milligrams(opening.remaining_g)
        elif digest in _snapshot_digests(f"spoolman:{row.id}:{row.archived}", opening):
            unchanged += 1
        else:
            conflicts.append(row.id)
    feeds, prints = source.compare_references(session, snapshot)
    return ImportPreview(
        switch_token=migration.preview_token(session, snapshot)
        if feeds is not None and not conflicts
        else None,
        feeds=feeds,
        prints=prints,
        new=new,
        tag_hints=tag_hints,
        archived=archived,
        active_grams=_grams(active_mg),
        unchanged=unchanged,
        conflicts=conflicts,
    )


def import_snapshot(
    session: Session,
    actor: User,
    snapshot: SpoolmanSnapshot,
    *,
    switch_token: str | None = None,
) -> ImportReceipt:
    """Apply one source's opening balances without overwriting subsequent local work."""
    opened: dict[int, LocalSpool] = {}
    with _command(session, actor, switching=switch_token is not None) as config:
        plan = (
            migration.disconnect(session, actor, config, snapshot, switch_token)
            if switch_token is not None
            else None
        )
        source.activate_local(config)
        for row in snapshot.root:
            opening = row.opening()
            digest, *legacy = _snapshot_digests(
                f"spoolman:{row.id}:{row.archived}", opening
            )
            if (
                _earlier_result(session, opening.operation_id, digest, *legacy)
                is not None
            ):
                continue
            spool = _open(session, actor, opening, digest, reason=f"Spoolman #{row.id}")
            spool.archived = row.archived
            spool.pending_nfc_uid = row.tag_hint()
            opened[row.id] = spool
        if plan is not None:
            migration.transfer(session, actor, opened, plan)
    return ImportReceipt(
        created=len(opened), unchanged=len(snapshot.root) - len(opened)
    )


def report_usage(
    session: Session,
    actor: User,
    spool_id: int,
    amount: LengthUse | WeightUse,
    operation_id: UUID,
) -> SpoolRecord:
    digest = sha256(f"use:{spool_id}:{amount.model_dump_json()}".encode()).hexdigest()
    with _command(session, actor) as config:
        if not config.local_inventory_enabled:
            raise OperationError("spool_not_found", kind=ErrorKind.NOT_FOUND)
        row = _earlier_result(session, operation_id, digest)
        if row is None:
            row = compat.roll(session, spool_id)
            if row.archived:
                raise OperationError("spool_archived", kind=ErrorKind.CONFLICT)
            used = compat.usage_mg(row, amount)
            ledger.append_movement(
                session,
                row,
                row.remaining_mg - used,
                kind=SpoolMovementKind.ADJUST,
                reason="External filament usage",
                operation_id=str(operation_id),
                digest=digest,
                actor_id=stored_id(actor),
            )
        result = compat.record(row)
    return result


def _manufacturer(row: LocalManufacturer) -> ManufacturerRead:
    return ManufacturerRead(
        custom_fields=CustomFields.model_validate(row.custom_fields)
        if row.custom_fields
        else None,
        id=row.id,
        name=row.name,
        revision=row.revision,
        notes=row.notes,
        tare_g=None if row.tare_mg is None else _grams(row.tare_mg),
    )


def _current_manufacturer(
    session: Session, manufacturer_id: UUID, revision: int
) -> LocalManufacturer:
    row = session.get(LocalManufacturer, manufacturer_id, populate_existing=True)
    if row is None:
        raise OperationError("manufacturer_not_found", kind=ErrorKind.NOT_FOUND)
    if row.revision != revision:
        raise OperationError("manufacturer_changed", kind=ErrorKind.CONFLICT)
    return row


def save_manufacturer(
    session: Session,
    actor: User,
    payload: ManufacturerCreate,
    manufacturer_id: UUID | None = None,
) -> ManufacturerRead:
    with _command(session, actor) as config:
        if source.selected(config) == InventorySource.SPOOLMAN:
            raise OperationError("spoolman_inventory_active", kind=ErrorKind.CONFLICT)
        key = payload.name.casefold()
        taken = session.exec(
            select(LocalManufacturer.id).where(col(LocalManufacturer.name_key) == key)
        ).one_or_none()
        if taken is not None and taken != manufacturer_id:
            raise OperationError("manufacturer_exists", kind=ErrorKind.CONFLICT)
        if isinstance(payload, ManufacturerUpdate):
            assert manufacturer_id is not None
            row = _current_manufacturer(session, manufacturer_id, payload.revision)
            row.revision += 1
        else:
            row = LocalManufacturer(name=payload.name, name_key=key)
        row.name = payload.name
        row.name_key = key
        row.tare_mg = _tare_milligrams(payload.tare_g)
        row.notes = payload.notes
        if "custom_fields" in payload.model_fields_set:
            fields = payload.custom_fields
            row.custom_fields = (
                fields.model_dump(mode="json") if fields and fields.extra else None
            )
        session.add(row)
        session.flush()
        result = _manufacturer(row)
    return result


def delete_manufacturer(
    session: Session, actor: User, manufacturer_id: UUID, revision: int
) -> None:
    with _command(session, actor):
        session.delete(_current_manufacturer(session, manufacturer_id, revision))


def define_field(
    session: Session, actor: User, payload: FieldDefinitionCreate
) -> FieldDefinitionRead:
    with _command(session, actor) as config:
        if source.selected(config) == InventorySource.SPOOLMAN:
            raise OperationError("spoolman_inventory_active", kind=ErrorKind.CONFLICT)
        key = payload.name.casefold()
        taken = session.exec(
            select(InventoryField.id).where(col(InventoryField.name_key) == key)
        ).one_or_none()
        if taken is not None:
            raise OperationError("inventory_field_exists", kind=ErrorKind.CONFLICT)
        row = InventoryField(name=payload.name, name_key=key, kind=payload.kind)
        session.add(row)
        result = FieldDefinitionRead.model_validate(row, from_attributes=True)
    return result


def remove_field(session: Session, actor: User, field_id: UUID) -> None:
    with _command(session, actor):
        row = session.get(InventoryField, field_id)
        if row is None:
            raise OperationError("inventory_field_not_found", kind=ErrorKind.NOT_FOUND)
        session.delete(row)
