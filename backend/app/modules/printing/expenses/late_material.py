"""Attach slicer facts to the physical attempt that pinned their source."""

import json
import re
from collections.abc import Callable, Mapping, Sequence
from math import isfinite
from typing import Any

from sqlalchemy import func
from sqlmodel import Session, col, select

from app.db.models import (
    SENTINEL_FILE_HASH,
    ArtifactMaterialRequirement,
    DerivativeKind,
    DerivativeState,
    File,
    FilePlate,
    FilePlateMaterialRequirement,
    FileType,
    Metadata,
    PrintJobState,
)
from app.db.models.attempt_receipts import AttemptSettlement
from app.db.models.production_attempts import (
    MATERIAL_PENDING,
    MaterialExtractionState,
    ProductionAttempt,
)
from app.db.scopes import live
from app.db.transactions import begin_write
from app.modules.derivatives import records
from app.modules.media.sliced_gcode import is_container
from app.modules.printing.expenses.money import CURRENCY_PATTERN

_BATCH = 256
_TERMINAL = frozenset(
    {PrintJobState.COMPLETED, PrintJobState.CANCELLED, PrintJobState.FAILED}
)
RequestSettlement = Callable[[Session, ProductionAttempt], None]
RequestSettlementBatch = Callable[[Session, set[int]], None]


def capture(session: Session, attempt: ProductionAttempt) -> None:
    """Pin the source at first observation, even before a derivative exists."""
    begin_write(session, immediate=True)
    file = session.exec(
        select(File)
        .where(
            File.id == attempt.file_id, File.model_id == attempt.model_id, live(File)
        )
        .with_for_update(read=True, key_share=True)
        .execution_options(populate_existing=True)
    ).one_or_none()
    if file is None:
        require_review(attempt, "revision_unavailable")
        return
    if file.file_type is not FileType.GCODE or file.sha256 == SENTINEL_FILE_HASH:
        return
    assert file.id is not None
    # The publisher locks File before selecting its pending attempts. Its
    # commit either precedes this read or includes the attempt we stage here.
    attempt.material_revision_sha256 = file.sha256
    attempt.material_extraction_state = MaterialExtractionState.PENDING
    derivative = records.rows_for(session, file).get(DerivativeKind.METADATA)
    if derivative is None or derivative.state is not DerivativeState.READY:
        return
    if is_container(file):
        plates = _by_plate(json.loads(derivative.output_json).get("plate_metadata", []))
        number = _selected_plate(attempt, plates)
        if number is None:
            require_review(attempt, "plate_unresolved")
            return
        tools = session.exec(
            select(func.count(col(FilePlateMaterialRequirement.tool_index)))
            .join(
                FilePlate,
                col(FilePlate.id) == col(FilePlateMaterialRequirement.plate_id),
            )
            .where(FilePlate.file_id == file.id, FilePlate.number == number)
        ).one()
        _accept(attempt, plates[number], number=number, tools=tools)
    else:
        metadata = session.exec(
            select(Metadata).where(Metadata.file_id == file.id)
        ).one_or_none()
        if metadata is None:
            return
        tools = session.exec(
            select(func.count(col(ArtifactMaterialRequirement.id))).where(
                ArtifactMaterialRequirement.file_id == file.id
            )
        ).one()
        _accept_plain(attempt, metadata.model_dump(), tools=tools)


def require_review(attempt: ProductionAttempt, reason: str) -> None:
    attempt.material_extraction_state = MaterialExtractionState.REVIEW
    attempt.gcode_material_evidence = {
        **(attempt.gcode_material_evidence or {}),
        "review_reason": reason,
    }


def _by_plate(
    entries: Sequence[Mapping[str, Any]],
) -> dict[int, Mapping[str, Any]]:
    return {entry["number"]: entry["metadata"] for entry in entries}


def _selected_plate(
    attempt: ProductionAttempt, plates: Mapping[int, object]
) -> int | None:
    requested = attempt.plate_index
    if requested is None:
        return next(iter(plates)) if len(plates) == 1 else None
    return requested if requested in plates else None


def _quantity(value: object) -> float | None:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if isfinite(value) and value >= 0:
            return float(value)
    return None


def _tool_count(metadata: Mapping[str, Any]) -> int:
    requirements = metadata.get("material_requirements")
    return len(requirements) if isinstance(requirements, list) else 0


def _accept_plain(
    attempt: ProductionAttempt, metadata: Mapping[str, Any], *, tools: int
) -> None:
    if attempt.plate_index is not None:
        require_review(attempt, "plate_unresolved")
        return
    _accept(attempt, metadata, number=None, tools=tools)


def _accept(
    attempt: ProductionAttempt,
    metadata: Mapping[str, Any],
    *,
    number: int | None,
    tools: int,
) -> None:
    grams = _quantity(metadata.get("filament_weight_g"))
    attempt.gcode_material_evidence = {
        "plate_index": number,
        "slicer_grams": grams,
        "slicer_length_mm": _quantity(metadata.get("filament_length_mm")),
        "slicer_cost_without_currency": _quantity(metadata.get("filament_cost")),
    }
    rates = attempt.production_rates or {}
    receipt = attempt.production_cost or {}
    currency = rates.get("currency") or receipt.get("currency")
    if not isinstance(currency, str) or not re.fullmatch(CURRENCY_PATTERN, currency):
        require_review(attempt, "currency_unknown")
        return
    if receipt.get("material") is None and attempt.cost is None:
        if _quantity(rates.get("material_per_kg")) is None:
            require_review(attempt, "material_price_unknown")
            return
        if attempt.filament_used_g is None and rates.get("slicer_grams") is None:
            if tools > 1:
                require_review(attempt, "material_breakdown_required")
                return
            if grams is None:
                require_review(attempt, "material_quantity_unknown")
                return
            # This is an estimate consumed by settlement only for completed
            # runs. Leave physical measurements and legacy amounts intact.
            attempt.production_rates = {**rates, "slicer_grams": grams}
    attempt.material_extraction_state = MaterialExtractionState.READY


def publish(
    session: Session,
    file: File,
    metadata: Mapping[str, Any],
    plate_metadata: Sequence[Mapping[str, Any]],
    plate_filaments: Mapping[int, Sequence[Mapping[str, Any]]],
    *,
    request: RequestSettlement,
    request_batch: RequestSettlementBatch,
) -> None:
    """Consume pending attempts under the successful derivative's File lock."""
    assert file.id is not None
    plates = _by_plate(plate_metadata)
    tool_counts = {
        number: len(plate_filaments[number])
        if number in plate_filaments
        else _tool_count(values)
        for number, values in plates.items()
    }
    plain_tools = _tool_count(metadata)
    container = is_container(file)
    cursor = 0
    while True:
        page = session.exec(
            select(ProductionAttempt)
            .where(
                ProductionAttempt.file_id == file.id,
                MATERIAL_PENDING,
                col(ProductionAttempt.id) > cursor,
            )
            .order_by(col(ProductionAttempt.id))
            .limit(_BATCH)
            .with_for_update()
            .execution_options(populate_existing=True)
        ).all()
        for attempt in page:
            if (
                attempt.material_revision_sha256 != file.sha256
                or attempt.model_id != file.model_id
            ):
                require_review(attempt, "revision_changed")
            elif container:
                number = _selected_plate(attempt, plates)
                if number is None:
                    require_review(attempt, "plate_unresolved")
                else:
                    _accept(
                        attempt,
                        plates[number],
                        number=number,
                        tools=tool_counts[number],
                    )
            else:
                _accept_plain(attempt, metadata, tools=plain_tools)
        _request_settlement(session, page, request, request_batch)
        if len(page) < _BATCH:
            return
        assert page[-1].id is not None
        cursor = page[-1].id


def _request_settlement(
    session: Session,
    attempts: Sequence[ProductionAttempt],
    request: RequestSettlement,
    request_batch: RequestSettlementBatch,
) -> None:
    terminal = [attempt for attempt in attempts if attempt.state in _TERMINAL]
    if not terminal:
        return
    identities = {attempt.id for attempt in terminal if attempt.id is not None}
    # Settlement uses the same Attempt -> AttemptSettlement lock order.
    waiting = {
        identity
        for identity, due_at in session.exec(
            select(col(AttemptSettlement.attempt_id), col(AttemptSettlement.due_at))
            .where(col(AttemptSettlement.attempt_id).in_(identities))
            .order_by(col(AttemptSettlement.attempt_id))
            .with_for_update()
        )
        if due_at is not None
    }
    if len(terminal) == 1:
        if not waiting:
            request(session, terminal[0])
    else:
        # Use the settlement owner's bulk admission path for a fan-out.
        request_batch(session, identities - waiting)
