from __future__ import annotations

import json
from collections import defaultdict
from collections.abc import Collection, Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from hashlib import sha256
from math import isfinite
from typing import Literal

from printstash_core.printers.material_stations import MaterialStation
from sqlalchemy import Row, null, union_all, update
from sqlalchemy.orm import Bundle
from sqlmodel import Session, col, select

from app.core.errors import ErrorKind, OperationError
from app.core.time import ensure_utc, utcnow
from app.db.models import (
    ArtifactMaterialRequirement,
    CompatibilityPolicy,
    File,
    FilePlateMaterialRequirement,
    LibraryRevision,
    LocalSpool,
    MaterialPresenceBasis,
    MaterialSlotState,
    MaterialSource,
    Metadata,
    Printer,
    PrinterMaterialSlot,
    PrinterPermission,
    PrinterRole,
    PrinterStatus,
    PrinterTool,
    SystemConfig,
    User,
)
from app.db.scopes import live
from app.db.transactions import begin_write, rollback_on_failure
from app.modules.derivatives.sliced_reads import plate_metadata
from app.modules.identity import printer_rbac
from app.modules.media.sliced_gcode import plate_requirements
from app.modules.printing import print_spools, spoolman_editing
from app.modules.printing.feed_fit import Feed, FeedFit, Need, fit_requirements
from app.modules.printing.printer_names import (
    FleetMachines,
    MachineFit,
    machine_key,
    machine_label,
)
from app.modules.printing.spool_inventory import source as inventory_source
from app.schemas.materials import (
    MAX_MANUAL_SLOTS,
    MAX_MANUAL_TOOLS,
    ArtifactRequirementRead,
    CompatibilityPrinterRead,
    CompatibilityRead,
    ManualMaterialStateUpdate,
    MaterialSlotRead,
    MaterialSlotWrite,
    MaterialToolRead,
    MaterialToolWrite,
    PrinterMaterialStateRead,
)

_DEFAULT_TOOL_KEY = "tool0"
_DEFAULT_TOOL_LABEL = "Tool 0"
NOZZLE_TOLERANCE_MM = 0.01
CONFIRMATION_REQUIRED = "material_mismatch_confirmation_required"
SLICED_FOR_OTHER_MACHINE = "sliced_for_other_machine"


class MaterialStateError(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


STATION_SOURCES = frozenset(MaterialSource(row.value) for row in MaterialStation)
"""The stations a printer describes by itself.

PrintStash shows them and cannot direct them, so no compatibility, routing or
start decision reads their slots.
"""
_DISPLAY_ONLY_SOURCES = STATION_SOURCES | {MaterialSource.MOONRAKER_SPOOLMAN}
"""Sources whose spool number points into an inventory PrintStash cannot identify.

Legacy Moonraker rows may still contain fields joined by such a number, so only
a station's own description of its slots is shown.
"""


def _provider_stale(provider_current: bool, observed_at: datetime | None) -> bool:
    return observed_at is None or not provider_current


def _confidence(
    source: MaterialSource,
) -> Literal["operator_set", "provider_reported", "externally_tracked"]:
    if source == MaterialSource.BAMBU_AMS or source in STATION_SOURCES:
        return "provider_reported"
    if source == MaterialSource.MOONRAKER_SPOOLMAN:
        return "externally_tracked"
    return "operator_set"


def read_material_state(session: Session, printer_id: int) -> PrinterMaterialStateRead:
    try:
        return read_material_states(session, [printer_id])[printer_id]
    except KeyError:
        raise MaterialStateError("printer_not_found") from None


def read_material_states(
    session: Session, printer_ids: Collection[int]
) -> dict[int, PrinterMaterialStateRead]:
    """The state of every live printer named, in one statement."""
    # One statement gives the version and both child collections from the same
    # snapshot. Join each child through its own reference to avoid a tool × slot
    # product. Column projections avoid reusing or refreshing cached ORM rows.
    references = union_all(
        select(
            col(PrinterTool.printer_id).label("printer_id"),
            col(PrinterTool.id).label("tool_id"),
            null().label("slot_id"),
        ).where(col(PrinterTool.printer_id).in_(printer_ids)),
        select(
            col(PrinterMaterialSlot.printer_id), null(), col(PrinterMaterialSlot.id)
        ).where(col(PrinterMaterialSlot.printer_id).in_(printer_ids)),
    ).subquery()
    printer_columns = Bundle(
        "printer",
        col(Printer.id),
        col(Printer.updated_at),
        col(Printer.status),
        col(Printer.provider_material_sync_enabled),
    )
    tool_columns = Bundle(
        "tool",
        col(PrinterTool.id),
        col(PrinterTool.tool_key),
        col(PrinterTool.label),
        col(PrinterTool.nozzle_diameter_mm),
        col(PrinterTool.source),
        col(PrinterTool.observed_at),
    )
    slot_columns = Bundle(
        "slot",
        col(PrinterMaterialSlot.id),
        col(PrinterMaterialSlot.slot_key),
        col(PrinterMaterialSlot.label),
        col(PrinterMaterialSlot.tool_key),
        col(PrinterMaterialSlot.state),
        col(PrinterMaterialSlot.presence_basis),
        col(PrinterMaterialSlot.source),
        col(PrinterMaterialSlot.material_type),
        col(PrinterMaterialSlot.material_brand),
        col(PrinterMaterialSlot.color_hex),
        col(PrinterMaterialSlot.tray_uuid),
        col(PrinterMaterialSlot.tray_info_idx),
        col(PrinterMaterialSlot.remain_percent),
        col(PrinterMaterialSlot.spool_id),
        col(PrinterMaterialSlot.spool_name),
        col(PrinterMaterialSlot.spool_filament_id),
        col(PrinterMaterialSlot.observed_at),
    )
    with session.no_autoflush:
        snapshot = session.execute(
            select(printer_columns, tool_columns, slot_columns)
            .select_from(Printer)
            .outerjoin(references, references.c.printer_id == col(Printer.id))
            .outerjoin(PrinterTool, col(PrinterTool.id) == references.c.tool_id)
            .outerjoin(
                PrinterMaterialSlot, col(PrinterMaterialSlot.id) == references.c.slot_id
            )
            .where(col(Printer.id).in_(printer_ids), live(Printer))
        ).all()
    found: dict[int, list[Row]] = defaultdict(list)
    for entry in snapshot:
        found[entry.printer.id].append(entry)
    return {printer_id: _material_state(rows) for printer_id, rows in found.items()}


def _material_state(snapshot: Sequence[Row]) -> PrinterMaterialStateRead:
    printer = snapshot[0].printer
    provider_current = (
        printer.provider_material_sync_enabled
        and printer.status not in {PrinterStatus.UNKNOWN, PrinterStatus.OFFLINE}
    )
    tools = [entry.tool for entry in snapshot if entry.tool.id is not None]
    rows = sorted(
        (entry.slot for entry in snapshot if entry.slot.id is not None),
        key=lambda slot: (slot.source.value, slot.slot_key),
    )
    active_provider_keys = {
        row.slot_key
        for row in rows
        if row.source == MaterialSource.BAMBU_AMS
        and not _provider_stale(provider_current, row.observed_at)
    }
    active_provider_tool_keys = {
        row.tool_key
        for row in tools
        if row.source != MaterialSource.MANUAL
        and not _provider_stale(provider_current, row.observed_at)
    }
    visible_tools = [
        MaterialToolRead(
            tool_key=row.tool_key,
            label=row.label,
            nozzle_diameter_mm=row.nozzle_diameter_mm,
            source=row.source,
            observed_at=row.observed_at,
            stale=row.source != MaterialSource.MANUAL
            and _provider_stale(provider_current, row.observed_at),
        )
        for row in tools
        if row.source != MaterialSource.MANUAL
        or row.tool_key not in active_provider_tool_keys
    ]
    # An unconfigured printer still has an editable default tool. Only a
    # material-state write persists operator-maintained tools.
    if not any(
        tool.tool_key == _DEFAULT_TOOL_KEY and not tool.stale for tool in visible_tools
    ):
        visible_tools.append(
            MaterialToolRead(
                tool_key=_DEFAULT_TOOL_KEY,
                label=_DEFAULT_TOOL_LABEL,
                source=MaterialSource.MANUAL,
            )
        )
    visible_tools.sort(key=lambda tool: (tool.tool_key, tool.stale, tool.source.value))
    visible = [
        row
        for row in rows
        if row.source != MaterialSource.MANUAL
        or row.slot_key not in active_provider_keys
    ]
    slots: list[MaterialSlotRead] = []
    for row in visible:
        tracked = row.source == MaterialSource.MOONRAKER_SPOOLMAN
        external = row.source in _DISPLAY_ONLY_SOURCES
        number = row.spool_id
        slots.append(
            MaterialSlotRead(
                slot_key=row.slot_key,
                label=row.label,
                tool_key=row.tool_key,
                state=MaterialSlotState.UNKNOWN if tracked else row.state,
                presence_basis=row.presence_basis,
                source=row.source,
                confidence=_confidence(row.source),  # type: ignore[arg-type]
                material_type=None if tracked else row.material_type,
                material_brand=None if tracked else row.material_brand,
                color_hex=None if tracked else row.color_hex,
                tray_uuid=None if external else row.tray_uuid,
                tray_info_idx=None if external else row.tray_info_idx,
                remain_percent=None if external else row.remain_percent,
                spool_id=None if external else row.spool_id,
                spool_name=None if external else row.spool_name,
                spool_filament_id=None if external else row.spool_filament_id,
                external_spool_id=(
                    number if external and type(number) is int and number > 0 else None
                ),
                observed_at=row.observed_at,
                stale=row.source != MaterialSource.MANUAL
                and _provider_stale(provider_current, row.observed_at),
            )
        )
    return PrinterMaterialStateRead(
        printer_id=printer.id,
        updated_at=printer.updated_at,
        provider_sync_enabled=printer.provider_material_sync_enabled,
        tools=visible_tools,
        slots=slots,
    )


def _local_slot_names(
    session: Session, slots: Sequence[MaterialSlotWrite]
) -> dict[str, str]:
    selections = [
        slot
        for slot in slots
        if slot.spool_selection_target is not None
        and inventory_source.is_local_target(slot.spool_selection_target)
    ]
    if not selections:
        return {}
    ids = {slot.spool_id for slot in selections if slot.spool_id is not None}
    names = dict(
        session.exec(
            select(LocalSpool.id, LocalSpool.name).where(
                col(LocalSpool.id).in_(ids), col(LocalSpool.archived).is_(False)
            )
        ).all()
    )
    result = {}
    for slot in selections:
        if (
            slot.spool_id is None
            or slot.spool_id not in names
            or slot.spool_filament_id is not None
        ):
            raise OperationError("stock_selection_changed", kind=ErrorKind.CONFLICT)
        result[slot.slot_key] = names[slot.spool_id]
    return result


def _selection_target(slots: Sequence[MaterialSlotWrite]) -> str | None:
    targets = set()
    for slot in slots:
        if slot.spool_selection_target is not None:
            if slot.spool_id is None:
                raise OperationError(
                    "spool_selection_unverified", kind=ErrorKind.UNPROCESSABLE
                )
            targets.add(slot.spool_selection_target)
    if len(targets) > 1:
        raise OperationError("spool_selection_unverified", kind=ErrorKind.UNPROCESSABLE)
    return next(iter(targets), None)


def _require_selection_authority(session: Session, actor: User, target: str) -> None:
    if print_spools.verify_selection_target(session, actor, target) is None:
        raise OperationError("spool_selection_unverified", kind=ErrorKind.FORBIDDEN)


def _require_manual_save_authority(
    session: Session, printer_id: int, actor: User
) -> None:
    # FOR SHARE orders admission against identity and grant edits in PostgreSQL.
    # SQLite already holds the writer reservation at this point.
    is_superuser = session.exec(
        select(col(User.is_superuser))
        .where(
            col(User.id) == actor.id,
            col(User.auth_version) == actor.auth_version,
            col(User.is_active).is_(True),
            live(User),
        )
        .with_for_update(read=True)
    ).one_or_none()
    if is_superuser is True:
        return
    if is_superuser is False:
        role = session.exec(
            select(col(PrinterPermission.role))
            .where(
                col(PrinterPermission.printer_id) == printer_id,
                col(PrinterPermission.user_id) == actor.id,
            )
            .with_for_update(read=True)
        ).one_or_none()
        if printer_rbac.role_allows(role, PrinterRole.PRINT):
            return
    raise OperationError("printer_permission_denied", kind=ErrorKind.FORBIDDEN)


def _claim_manual_save(
    session: Session,
    printer_id: int,
    expected: datetime | None,
    actor: User,
    target: str | None,
) -> datetime:
    begin_write(session, immediate=True)
    live_printer = (col(Printer.id) == printer_id, live(Printer))
    # NO KEY UPDATE lets an enqueue holding the same User insert its printer
    # FK while this save waits for the User.
    claimed_printer = session.exec(
        select(col(Printer.id)).where(*live_printer).with_for_update(key_share=True)
    ).one_or_none()
    if claimed_printer is None:
        raise MaterialStateError("printer_not_found")
    statement = update(Printer).where(*live_printer)
    if expected is not None:
        expected_utc = ensure_utc(expected).replace(tzinfo=None)
        statement = statement.where(col(Printer.updated_at) == expected_utc)
    if target is not None:
        # Match the printer → configuration → actor order of spool operations.
        # The proof verifier locks and checks the live superuser.
        session.exec(
            select(col(SystemConfig.id))
            .where(col(SystemConfig.id) == 1)
            .with_for_update()
        ).first()
        _require_selection_authority(session, actor, target)
        edit, config = spoolman_editing.read(session)
        if config is None or target != inventory_source.stock_target(edit, config):
            raise OperationError(
                "spool_selection_target_changed", kind=ErrorKind.PRECONDITION_FAILED
            )
        statement = statement.where(
            select(col(SystemConfig.id))
            .where(
                col(SystemConfig.id) == 1,
                col(SystemConfig.local_inventory_enabled).is_(True)
                if config.local_inventory_enabled
                else col(SystemConfig.spoolman_enabled).is_(True),
                col(SystemConfig.spoolman_target_version)
                == config.spoolman_target_version,
            )
            .exists(),
            select(col(LibraryRevision.id))
            .where(
                col(LibraryRevision.id) == 1,
                col(LibraryRevision.epoch) == edit.edit_epoch,
            )
            .exists(),
            select(col(User.id))
            .where(
                col(User.id) == actor.id,
                col(User.auth_version) == actor.auth_version,
                col(User.is_active).is_(True),
                col(User.is_superuser).is_(True),
                live(User),
            )
            .exists(),
        )
    else:
        _require_manual_save_authority(session, printer_id, actor)
    now = utcnow()
    saved = session.execute(
        statement.values(updated_by=actor.id, updated_at=now)
        .returning(col(Printer.id))
        .execution_options(synchronize_session=False)
    ).scalar_one_or_none()
    if saved is not None:
        return now
    if target is not None:
        _require_selection_authority(session, actor, target)
    raise MaterialStateError("material_state_changed")


def _observation_facts(slot: PrinterMaterialSlot) -> tuple:
    return (
        slot.tool_key,
        slot.state,
        slot.material_type,
        slot.material_brand,
        slot.color_hex,
        slot.spool_id,
        slot.spool_name,
        slot.spool_filament_id,
    )


def replace_manual_state(
    session: Session,
    printer_id: int,
    payload: ManualMaterialStateUpdate,
    current_user: User,
) -> PrinterMaterialStateRead:
    with rollback_on_failure(session):
        receipt = _stage_manual_state(session, printer_id, payload, current_user)
        session.commit()
        return receipt


def _stage_manual_state(
    session: Session,
    printer_id: int,
    payload: ManualMaterialStateUpdate,
    current_user: User,
) -> PrinterMaterialStateRead:
    tools = {row.tool_key: row for row in payload.tools}
    slot_keys = {row.slot_key for row in payload.slots}
    removed = set(payload.removed_slot_keys)
    if (
        len(tools) != len(payload.tools)
        or len(slot_keys) != len(payload.slots)
        or len(removed) != len(payload.removed_slot_keys)
        or slot_keys & removed
    ):
        raise MaterialStateError("material_slot_duplicate")
    merge = payload.mode == "merge"
    if merge and payload.expected_updated_at is None:
        raise MaterialStateError("material_state_version_required")
    if removed and not merge:
        raise MaterialStateError("material_slot_removal_requires_merge")
    for row in payload.slots:
        if row.state == MaterialSlotState.LOADED and not row.material_type:
            raise MaterialStateError("loaded_material_type_required")

    referenced_tools = {
        row.tool_key for row in payload.slots if row.tool_key is not None
    }
    if not merge and referenced_tools - tools.keys():
        raise MaterialStateError("material_slot_tool_unknown")
    target = _selection_target(payload.slots)
    with session.no_autoflush:
        now = _claim_manual_save(
            session, printer_id, payload.expected_updated_at, current_user, target
        )
    previous_tools = {
        row.tool_key: row
        for row in session.exec(
            select(PrinterTool)
            .where(
                PrinterTool.printer_id == printer_id,
                PrinterTool.source == MaterialSource.MANUAL,
            )
            .execution_options(populate_existing=True)
        ).all()
    }
    previous_slots = {
        row.slot_key: row
        for row in session.exec(
            select(PrinterMaterialSlot)
            .where(
                PrinterMaterialSlot.printer_id == printer_id,
                PrinterMaterialSlot.source == MaterialSource.MANUAL,
            )
            .execution_options(populate_existing=True)
        ).all()
    }
    if merge:
        # Validate against persisted manual facts, including rows hidden by
        # current provider data, while holding the printer's write claim.
        known_tools = previous_tools.keys() | tools.keys()
        if _DEFAULT_TOOL_KEY in referenced_tools - known_tools:
            tools[_DEFAULT_TOOL_KEY] = MaterialToolWrite(
                tool_key=_DEFAULT_TOOL_KEY, label=_DEFAULT_TOOL_LABEL
            )
            known_tools.add(_DEFAULT_TOOL_KEY)
        if referenced_tools - known_tools:
            raise MaterialStateError("material_slot_tool_unknown")
        if (
            len(known_tools) > MAX_MANUAL_TOOLS
            or len((previous_slots.keys() - removed) | slot_keys) > MAX_MANUAL_SLOTS
        ):
            raise MaterialStateError("material_state_limit_exceeded")
        for key in removed & previous_slots.keys():
            session.delete(previous_slots[key])
    else:
        for tool in previous_tools.values():
            session.delete(tool)
        for slot in previous_slots.values():
            session.delete(slot)
        # Retire the old unique keys before inserting replacements.
        session.flush()

    for item in tools.values():
        previous_tool = previous_tools.get(item.tool_key) if merge else None
        if previous_tool is not None:
            if isinstance(item, MaterialToolWrite):
                previous_tool.label = item.label.strip()
            previous_tool.nozzle_diameter_mm = item.nozzle_diameter_mm
            previous_tool.updated_by = current_user.id
            previous_tool.updated_at = now
            continue
        session.add(
            PrinterTool(
                printer_id=printer_id,
                tool_key=item.tool_key,
                label=item.label.strip()
                if isinstance(item, MaterialToolWrite)
                else _DEFAULT_TOOL_LABEL,
                nozzle_diameter_mm=item.nozzle_diameter_mm,
                source=MaterialSource.MANUAL,
                created_by=current_user.id,
                updated_by=current_user.id,
                created_at=now,
                updated_at=now,
            )
        )
    local_names = _local_slot_names(session, payload.slots)
    for item in payload.slots:
        replacement = PrinterMaterialSlot(
            printer_id=printer_id,
            slot_key=item.slot_key,
            label=item.label.strip(),
            tool_key=item.tool_key,
            state=item.state,
            source=MaterialSource.MANUAL,
            presence_basis=MaterialPresenceBasis.DECLARED,
            material_type=item.material_type.strip() if item.material_type else None,
            material_brand=item.material_brand.strip() if item.material_brand else None,
            color_hex=item.color_hex,
            spool_id=item.spool_id,
            spool_name=local_names.get(item.slot_key, item.spool_name),
            spool_filament_id=item.spool_filament_id,
            observed_at=now,
            created_by=current_user.id,
            updated_by=current_user.id,
            created_at=now,
            updated_at=now,
        )
        previous = previous_slots.get(replacement.slot_key)
        if (
            previous is not None
            and item.spool_selection_target is None
            and _observation_facts(previous) == _observation_facts(replacement)
        ):
            replacement.observed_at = previous.observed_at
        if merge and previous is not None:
            previous.sqlmodel_update(
                {
                    "label": replacement.label,
                    "tool_key": replacement.tool_key,
                    "state": replacement.state,
                    "presence_basis": replacement.presence_basis,
                    "material_type": replacement.material_type,
                    "material_brand": replacement.material_brand,
                    "color_hex": replacement.color_hex,
                    "spool_id": replacement.spool_id,
                    "spool_name": replacement.spool_name,
                    "spool_filament_id": replacement.spool_filament_id,
                    "observed_at": replacement.observed_at,
                    "updated_by": replacement.updated_by,
                    "updated_at": replacement.updated_at,
                }
            )
        else:
            session.add(replacement)
    # Capture this save's facts and version while the printer write is held.
    # A later writer may advance both before control returns to this caller.
    session.flush()
    return read_material_state(session, printer_id)


@dataclass(frozen=True)
class CompatibilityResult:
    verdict: Literal["compatible", "mismatch", "unknown"]
    reasons: tuple[str, ...]
    missing_materials: tuple[str, ...] = ()
    color_advisories: tuple[str, ...] = ()
    compatibility_confirmation: str | None = None


def _normalise(value: str) -> str:
    return value.strip().casefold()


def material_requirements(
    session: Session, file_id: int, plate_index: int | None
) -> list[ArtifactMaterialRequirement | FilePlateMaterialRequirement]:
    if plate_index is not None:
        return list(plate_requirements(session, file_id, plate_index)[1])
    return list(
        session.exec(
            select(ArtifactMaterialRequirement)
            .where(ArtifactMaterialRequirement.file_id == file_id)
            .order_by(col(ArtifactMaterialRequirement.tool_index))
        ).all()
    )


def _on_another_machine(result: CompatibilityResult) -> CompatibilityResult:
    """Reduce *result* to what a person is asked about.

    A feed that becomes known or unknown then leaves the confirmation valid.
    """
    mismatches = [name for name in result.reasons if name.endswith("mismatch")]
    return replace(
        result,
        verdict="mismatch",
        reasons=(SLICED_FOR_OTHER_MACHINE, *mismatches),
        missing_materials=result.missing_materials
        if "material_type_mismatch" in mismatches
        else (),
    )


def compatibility_for_printer(
    session: Session,
    file_id: int,
    printer_id: int,
    plate_index: int | None = None,
    machines: FleetMachines | None = None,
) -> CompatibilityResult:
    artifact = session.get(File, file_id)
    printer = session.get(Printer, printer_id)
    if artifact is None or artifact.deleted_at is not None:
        raise MaterialStateError("file_not_found")
    if printer is None or printer.deleted_at is not None:
        raise MaterialStateError("printer_not_found")
    metadata = session.exec(select(Metadata).where(Metadata.file_id == file_id)).first()
    sliced_for = metadata.printer_model if metadata else None
    other_machine = False
    if machine_key(sliced_for or ""):
        machines = machines or FleetMachines.read(session)
        other_machine = machines.fit(sliced_for, printer_id) is MachineFit.OTHER
    requirements = material_requirements(session, file_id, plate_index)
    if plate_index is not None and not requirements and not other_machine:
        return CompatibilityResult("unknown", ("job_material_unknown",))
    if plate_index is None:
        nozzle = metadata.nozzle_diameter_mm if metadata else None
    else:
        nozzle = next(
            (
                row.metadata.nozzle_diameter_mm
                for row in plate_metadata(session, artifact)
                if row.number == plate_index
            ),
            None,
        )
    state = read_material_state(session, printer_id)
    result = compatibility_for_material_state(requirements, nozzle, state)
    if other_machine:
        result = _on_another_machine(result)
    if result.verdict != "mismatch":
        return result

    # Hash the effective facts that explain the mismatch. Provider heartbeats,
    # spool counters and labels have no bearing on the operator's decision.
    slots = [
        (
            slot.slot_key,
            slot.source.value,
            slot.tool_key or "",
            slot.state.value,
            _normalise(slot.material_type or ""),
        )
        for slot in state.slots
        if not slot.stale
        and slot.source not in _DISPLAY_ONLY_SOURCES
        and "material_type_mismatch" in result.reasons
    ]
    tools = [
        (tool.tool_key, tool.source.value, tool.nozzle_diameter_mm)
        for tool in state.tools
        if not tool.stale
        and tool.nozzle_diameter_mm is not None
        and "nozzle_diameter_mismatch" in result.reasons
    ]
    if (nozzle is not None and not isfinite(nozzle)) or any(
        not isfinite(diameter) for _, _, diameter in tools
    ):
        return result
    facts = (
        1,
        printer_id,
        file_id,
        artifact.sha256,
        plate_index,
        nozzle,
        sorted(
            (
                row.tool_index,
                _normalise(row.material_type or ""),
                _normalise(row.color_hex or ""),
            )
            for row in requirements
        ),
        sorted(slots),
        sorted(tools),
        result.reasons,
        result.missing_materials,
    )
    if other_machine:
        assert machines is not None
        facts += (machine_key(sliced_for or ""), sorted(machines.own(printer_id)))
    return replace(
        result,
        compatibility_confirmation=sha256(
            json.dumps(facts, separators=(",", ":")).encode()
        ).hexdigest(),
    )


def require_compatibility_confirmation(
    session: Session,
    file_id: int,
    printer_id: int,
    plate_index: int | None,
    policy: CompatibilityPolicy,
    confirmation: str | None,
) -> str | None:
    """Check a bound destination and return the evidence accepted for admission."""
    try:
        result = compatibility_for_printer(session, file_id, printer_id, plate_index)
    except MaterialStateError as exc:
        raise OperationError(exc.code, kind=ErrorKind.NOT_FOUND) from exc
    if result.verdict == "compatible":
        return None
    if result.verdict == "mismatch":
        if (
            policy == CompatibilityPolicy.ALLOW_MISMATCH
            and confirmation is not None
            and result.compatibility_confirmation == confirmation
        ):
            return confirmation
        raise OperationError(CONFIRMATION_REQUIRED, kind=ErrorKind.CONFLICT)
    if policy == CompatibilityPolicy.ALLOW_MISMATCH and confirmation is not None:
        raise OperationError(CONFIRMATION_REQUIRED, kind=ErrorKind.CONFLICT)
    return None


def require_machine_confirmation(
    session: Session,
    file_id: int,
    printer_id: int,
    plate_index: int | None,
    policy: CompatibilityPolicy,
    confirmation: str | None,
) -> str | None:
    """Check a print without a verified spool plan and return the evidence used.

    Its policy alone still accepts a material or nozzle that differs. A file
    sliced for another machine also needs the evidence of what was confirmed.
    """
    try:
        result = compatibility_for_printer(session, file_id, printer_id, plate_index)
    except MaterialStateError as exc:
        raise OperationError(exc.code, kind=ErrorKind.NOT_FOUND) from exc
    if result.verdict != "mismatch":
        return None
    if policy == CompatibilityPolicy.ALLOW_MISMATCH:
        if SLICED_FOR_OTHER_MACHINE not in result.reasons:
            return None
        if confirmation and result.compatibility_confirmation == confirmation:
            return confirmation
    raise OperationError(CONFIRMATION_REQUIRED, kind=ErrorKind.CONFLICT)


def physical_slots(state: PrinterMaterialStateRead) -> list[MaterialSlotRead]:
    """The feeds a report or a person vouches for right now."""
    return [
        row
        for row in state.slots
        if not row.stale and row.source not in _DISPLAY_ONLY_SOURCES
    ]


def feeds_are_complete(state: PrinterMaterialStateRead) -> bool:
    """Whether a material no feed names is known to be missing."""
    slots = physical_slots(state)
    return bool(slots) and all(
        row.state == MaterialSlotState.EMPTY
        or (row.state == MaterialSlotState.LOADED and bool(row.material_type))
        for row in slots
    )


def known_nozzles(state: PrinterMaterialStateRead) -> frozenset[float]:
    return frozenset(
        row.nozzle_diameter_mm
        for row in state.tools
        if not row.stale and row.nozzle_diameter_mm is not None
    )


def compatibility_for_material_state(
    requirements: Sequence[ArtifactMaterialRequirement | FilePlateMaterialRequirement],
    nozzle: float | None,
    state: PrinterMaterialStateRead,
) -> CompatibilityResult:
    required_types = {
        _normalise(row.material_type)
        for row in requirements
        if row.material_type and row.material_type.strip()
    }
    if not required_types and nozzle is None:
        return CompatibilityResult("unknown", ("job_material_unknown",))

    slots = physical_slots(state)
    loaded = [row for row in slots if row.state == MaterialSlotState.LOADED]
    explicit_slots = [row for row in slots if row.state != MaterialSlotState.UNKNOWN]
    nozzles = known_nozzles(state)
    if not explicit_slots and not nozzles:
        return CompatibilityResult("unknown", ("printer_material_unknown",))

    feed_fit = fit_requirements(
        [
            Need(row.tool_index, row.material_type, row.color_hex)
            for row in requirements
            if row.material_type and row.material_type.strip()
        ],
        [
            Feed(row.material_type, row.color_hex, row.tool_key)
            for row in loaded
            if row.material_type and row.material_type.strip()
        ],
    )
    missing = list(feed_fit.short_types)
    reasons: list[str] = []
    if missing and feeds_are_complete(state):
        reasons.append("material_type_mismatch")
    elif missing:
        reasons.append("printer_material_incomplete")
    elif feed_fit.fit == FeedFit.UNMAPPED:
        reasons.append("tool_feed_mapping_unknown")
    if nozzle is not None:
        if nozzles and not any(
            abs(value - nozzle) <= NOZZLE_TOLERANCE_MM for value in nozzles
        ):
            reasons.append("nozzle_diameter_mismatch")
        elif not nozzles:
            reasons.append("printer_nozzle_unknown")

    color_advisories = list(feed_fit.color_advisories)
    mismatch_reasons = [reason for reason in reasons if reason.endswith("mismatch")]
    if mismatch_reasons:
        return CompatibilityResult(
            "mismatch", tuple(reasons), tuple(missing), tuple(color_advisories)
        )
    if reasons or (required_types and not explicit_slots):
        return CompatibilityResult(
            "unknown",
            tuple(reasons or ["printer_material_unknown"]),
            tuple(missing),
            tuple(color_advisories),
        )
    return CompatibilityResult("compatible", (), (), tuple(color_advisories))


def compatibility_report(
    session: Session,
    file_id: int,
    printer_ids: list[int],
    plate_index: int | None = None,
) -> CompatibilityRead:
    requirements = material_requirements(session, file_id, plate_index)
    metadata = session.exec(select(Metadata).where(Metadata.file_id == file_id)).first()
    sliced_for = metadata.printer_model if metadata else None
    machines = FleetMachines.read(session) if sliced_for else FleetMachines()
    return CompatibilityRead(
        file_id=file_id,
        sliced_for=machine_label(sliced_for),
        requirements=[
            ArtifactRequirementRead(
                tool_index=row.tool_index,
                material_type=row.material_type,
                color_hex=row.color_hex,
            )
            for row in requirements
        ],
        nozzle_diameter_mm=metadata.nozzle_diameter_mm if metadata else None,
        printers=[
            CompatibilityPrinterRead(
                printer_id=printer_id,
                verdict=(
                    result := compatibility_for_printer(
                        session, file_id, printer_id, plate_index, machines
                    )
                ).verdict,  # type: ignore[arg-type]
                reasons=list(result.reasons),
                missing_materials=list(result.missing_materials),
                color_advisories=list(result.color_advisories),
                compatibility_confirmation=result.compatibility_confirmation,
            )
            for printer_id in printer_ids
        ],
    )
