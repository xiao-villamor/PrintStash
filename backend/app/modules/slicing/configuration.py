from __future__ import annotations

from dataclasses import dataclass

from sqlmodel import Session, col, select

from app.core.errors import ErrorKind, OperationError
from app.core.time import ensure_utc
from app.db.models import (
    FilamentProfile,
    MaterialSlotState,
    Printer,
    PrinterPermission,
    PrinterProfile,
    PrinterRole,
    User,
)
from app.db.scopes import live
from app.db.stored_ids import stored_id
from app.modules.administration import runtime_config
from app.modules.identity import printer_rbac
from app.modules.printing import costing, materials, printer_names
from app.modules.printing.feed_fit import normalise
from app.schemas.materials import MaterialSlotRead, PrinterMaterialStateRead
from app.schemas.production_costing import PrinterExpenses
from app.schemas.slicing import (
    FeedOption,
    FilamentOption,
    PrinterOption,
    SliceConfiguration,
    SliceInput,
    SlicePlan,
    SliceProfile,
    SliceTarget,
    SlicingProfiles,
)

from .provider import Catalog


def _incompatible() -> OperationError:
    return OperationError("slicing_incompatible", kind=ErrorKind.UNPROCESSABLE)


def authorize(session: Session, user: User, plan: SlicePlan) -> None:
    printer_id = plan.configuration.printer_id
    if printer_id is not None:
        printer_rbac.require_printer_role(session, user, printer_id, PrinterRole.VIEW)


def _filament(row: FilamentProfile) -> FilamentOption:
    if not row.material_type or not row.material_type.strip():
        raise _incompatible()
    return FilamentOption(
        id=stored_id(row),
        name=row.name,
        material=row.material_type.strip(),
        cost_per_kg=row.cost_per_kg,
    )


def _feed(slot: MaterialSlotRead) -> FeedOption:
    if not slot.material_type:
        raise _incompatible()
    return FeedOption(
        id=f"{slot.source.value}:{slot.slot_key}",
        label=slot.label,
        material=slot.material_type.strip(),
        spool_id=slot.spool_id,
        spool_name=slot.spool_name,
        observed_at=ensure_utc(slot.observed_at) if slot.observed_at else None,
        stale=slot.stale,
    )


@dataclass(frozen=True)
class _Machine:
    printer: Printer
    profile: PrinterProfile | None
    state: PrinterMaterialStateRead

    def accepts(self, profile: SliceProfile) -> bool:
        names = printer_names.machine_keys(self.printer, self.profile)
        if names != {printer_names.machine_key(profile.machine_model)}:
            return False
        nozzles = materials.known_nozzles(self.state)
        if not nozzles and self.profile and self.profile.nozzle_diameter_mm:
            nozzles = frozenset({self.profile.nozzle_diameter_mm})
        return (
            len(nozzles) == 1
            and abs(next(iter(nozzles)) - profile.nozzle_mm)
            <= materials.NOZZLE_TOLERANCE_MM
        )

    def loaded(self) -> tuple[MaterialSlotRead, ...]:
        return tuple(
            slot
            for slot in materials.physical_slots(self.state)
            if slot.state == MaterialSlotState.LOADED
            and slot.material_type
            and slot.material_type.strip()
        )

    def option(self, profiles: tuple[SliceProfile, ...]) -> PrinterOption:
        return PrinterOption(
            id=stored_id(self.printer),
            name=self.printer.name,
            model=self.printer.model_name
            or (self.profile.printer_model if self.profile else None)
            or self.printer.name,
            profile_ids=tuple(
                profile.id for profile in profiles if self.accepts(profile)
            ),
            feeds=tuple(_feed(slot) for slot in self.loaded()),
        )


def _machines(
    session: Session, user: User, printer_id: int | None = None
) -> list[_Machine]:
    query = (
        select(Printer, PrinterProfile)
        .outerjoin(
            PrinterProfile, col(PrinterProfile.id) == col(Printer.cost_profile_id)
        )
        .where(live(Printer))
    )
    if not user.is_superuser:
        query = query.join(
            PrinterPermission, col(PrinterPermission.printer_id) == col(Printer.id)
        ).where(PrinterPermission.user_id == stored_id(user))
    if printer_id is not None:
        query = query.where(Printer.id == printer_id)
    rows = session.exec(
        query.order_by(col(Printer.name), col(Printer.id))
        .limit(256)
        .execution_options(populate_existing=True)
    ).all()
    ids = [stored_id(printer) for printer, _ in rows]
    states = materials.read_material_states(session, ids) if ids else {}
    return [
        _Machine(printer, profile, state)
        for printer, profile in rows
        if (state := states.get(stored_id(printer))) is not None
    ]


def profiles(
    session: Session, user: User, catalog: Catalog, *, include_printers: bool
) -> SlicingProfiles:
    if not include_printers:
        return SlicingProfiles(profiles=catalog.profiles, printers=(), filaments=())
    supply = sorted(
        costing.cost_profiles(session),
        key=lambda row: (row.name.casefold(), stored_id(row)),
    )
    return SlicingProfiles(
        profiles=catalog.profiles,
        printers=tuple(
            machine.option(catalog.profiles) for machine in _machines(session, user)
        ),
        filaments=tuple(
            _filament(row)
            for row in supply
            if row.material_type and row.material_type.strip()
        ),
    )


def _price(
    session: Session,
    profile: SliceProfile,
    config: SliceConfiguration,
    slot: MaterialSlotRead | None,
) -> FilamentOption | None:
    if config.filament_profile_id is not None:
        row = session.get(
            FilamentProfile, config.filament_profile_id, populate_existing=True
        )
        if row is None:
            raise _incompatible()
    elif slot is not None and slot.spool_id and slot.spool_filament_id:
        rows = session.exec(
            select(FilamentProfile)
            .where(FilamentProfile.spoolman_filament_id == slot.spool_filament_id)
            .limit(2)
        ).all()
        if len(rows) != 1:
            return None
        row = rows[0]
    else:
        return None
    option = _filament(row)
    if normalise(option.material) != normalise(profile.material) or (
        row.diameter_mm is not None
        and abs(row.diameter_mm - profile.filament_diameter_mm) > 0.01
    ):
        raise _incompatible()
    return option


def _target(
    session: Session, user: User, config: SliceConfiguration, profile: SliceProfile
) -> SliceTarget | None:
    if config.printer_id is None and config.filament_profile_id is None:
        return None
    machine, slot, feed = None, None, None
    if config.printer_id is not None:
        printer_rbac.require_printer_role(
            session, user, config.printer_id, PrinterRole.VIEW
        )
        choices = _machines(session, user, config.printer_id)
        if len(choices) != 1 or not choices[0].accepts(profile):
            raise _incompatible()
        machine = choices[0]
        if config.feed_id is not None:
            slot = next(
                (slot for slot in machine.loaded() if _feed(slot).id == config.feed_id),
                None,
            )
            if slot is None or config.spool_id != slot.spool_id:
                raise OperationError("slicing_spool_changed", kind=ErrorKind.CONFLICT)
            feed = _feed(slot)
            if normalise(feed.material) != normalise(profile.material):
                raise _incompatible()
    linked = machine.profile if machine else None
    return SliceTarget(
        printer_name=machine.printer.name if machine else None,
        printer_profile_id=linked.id if linked else None,
        expenses=PrinterExpenses.model_validate(linked.expenses)
        if linked and linked.expenses
        else None,
        feed=feed,
        filament=_price(session, profile, config, slot),
    )


def plan(session: Session, user: User, item: SliceInput, catalog: Catalog) -> SlicePlan:
    config = item.configuration
    profile = next(
        (row for row in catalog.profiles if row.id == config.profile_id), None
    )
    if (
        config.engine_id != catalog.identity.id
        or profile is None
        or profile.sha256 != config.profile_sha256
    ):
        raise OperationError("slicing_profile_changed", kind=ErrorKind.CONFLICT)
    if config.settings.layer_height not in profile.layer_heights_mm:
        raise _incompatible()
    return SlicePlan(
        **item.model_dump(),
        engine=catalog.identity,
        profile=profile,
        target=_target(session, user, config, profile),
        warnings=(),
        currency=runtime_config.currency(session),
    )
