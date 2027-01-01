"""Present the local roll's own filament snapshot to Spoolman clients."""

import json
from math import pi

from sqlmodel import Session, col, select

from app.core.errors import ErrorKind, OperationError
from app.db.models import LocalSpool
from app.db.stored_ids import stored_id
from app.modules.printing.spool_inventory import specifications
from app.schemas.spool_compat import (
    LengthUse,
    SpoolFilament,
    SpoolRecord,
    SpoolVendor,
    WeightUse,
)


def roll(session: Session, spool_id: int) -> LocalSpool:
    row = session.get(LocalSpool, spool_id, populate_existing=True)
    if row is None:
        raise OperationError("spool_not_found", kind=ErrorKind.NOT_FOUND)
    return row


def usage_mg(row: LocalSpool, amount: LengthUse | WeightUse) -> int:
    if isinstance(amount, WeightUse):
        grams = amount.use_weight
    else:
        props = specifications.properties(row)
        if props is None or props.diameter_mm is None or props.density_g_cm3 is None:
            raise OperationError(
                "spool_dimensions_required", kind=ErrorKind.UNPROCESSABLE
            )
        grams = (
            amount.use_length
            * pi
            * (props.diameter_mm / 2) ** 2
            * props.density_g_cm3
            / 1000
        )
    mg = round(grams * 1000)
    if mg <= 0:
        raise OperationError("spool_usage_too_small", kind=ErrorKind.UNPROCESSABLE)
    if mg > row.remaining_mg:
        raise OperationError("spool_balance_negative", kind=ErrorKind.UNPROCESSABLE)
    return mg


def record(row: LocalSpool) -> SpoolRecord:
    props = specifications.properties(row)
    starting = row.initial_mg / 1000
    remaining = row.remaining_mg / 1000
    used = max(0, row.initial_mg - row.remaining_mg) / 1000
    tare = row.tare_mg / 1000 if row.tare_mg is not None else None

    def length(grams: float) -> float | None:
        if props is None or props.diameter_mm is None or props.density_g_cm3 is None:
            return None
        return grams * 1000 / (props.density_g_cm3 * pi * (props.diameter_mm / 2) ** 2)

    return SpoolRecord(
        id=stored_id(row),
        registered=row.created_at,
        filament=SpoolFilament(
            id=stored_id(row),
            registered=row.created_at,
            name=row.name,
            material=row.material,
            vendor=SpoolVendor(name=row.vendor) if row.vendor else None,
            color_hex=row.color_hex,
            diameter=props.diameter_mm if props else None,
            density=props.density_g_cm3 if props else None,
            weight=starting,
            spool_weight=tare,
            external_id=props.product_id if props else None,
        ),
        initial_weight=starting,
        spool_weight=tare,
        remaining_weight=remaining,
        used_weight=used,
        remaining_length=length(remaining),
        used_length=length(used),
        archived=row.archived,
        location=row.location,
        price=props.price if props else None,
        lot_nr=props.lot if props else None,
        comment=props.notes if props else None,
        extra={key: json.dumps(value) for key, value in props.extra.items()}
        if props
        else {},
    )


def records(
    session: Session, allow_archived: bool, offset: int, limit: int | None
) -> list[SpoolRecord]:
    query = select(LocalSpool).order_by(col(LocalSpool.id)).offset(offset)
    if not allow_archived:
        query = query.where(col(LocalSpool.archived).is_(False))
    if limit is not None:
        query = query.limit(limit)
    return [record(row) for row in session.exec(query)]
