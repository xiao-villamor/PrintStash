from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import or_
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
    FeedSupply,
    FilamentOption,
    InventorySupply,
    MaterialTarget,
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


def _profile_price(row: FilamentProfile, profile: SliceProfile) -> FilamentOption:
    option = _filament(row)
    if normalise(option.material) != normalise(profile.material) or (
        row.diameter_mm is not None
        and abs(row.diameter_mm - profile.filament_diameter_mm) > 0.01
    ):
        raise _incompatible()
    return option


def _material_targets(
    session: Session,
    machine: _Machine | None,
    config: SliceConfiguration,
    profile: SliceProfile,
) -> tuple[MaterialTarget, ...]:
    primary: FeedSupply | InventorySupply | None = None
    if config.feed_id is not None:
        primary = FeedSupply(feed_id=config.feed_id, spool_id=config.spool_id)
    elif config.filament_profile_id is not None:
        primary = InventorySupply(filament_profile_id=config.filament_profile_id)
    assignments = (primary, *(slot.supply for slot in config.filaments[1:]))
    feeds = {_feed(slot).id: slot for slot in machine.loaded()} if machine else {}
    inventory_ids = set[int]()
    spool_filaments = set[int]()
    for choice in assignments:
        if isinstance(choice, InventorySupply):
            inventory_ids.add(choice.filament_profile_id)
        elif isinstance(choice, FeedSupply):
            slot = feeds.get(choice.feed_id)
            if slot is None or slot.spool_id != choice.spool_id or slot.stale:
                raise OperationError("slicing_spool_changed", kind=ErrorKind.CONFLICT)
            if normalise(_feed(slot).material) != normalise(profile.material):
                raise _incompatible()
            if slot.spool_id and slot.spool_filament_id:
                spool_filaments.add(slot.spool_filament_id)

    by_id = dict[int, FilamentProfile]()
    by_spool = dict[int, list[FilamentProfile]]()
    if inventory_ids or spool_filaments:
        rows = session.exec(
            select(FilamentProfile)
            .where(
                or_(
                    col(FilamentProfile.id).in_(inventory_ids),
                    col(FilamentProfile.spoolman_filament_id).in_(spool_filaments),
                )
            )
            .execution_options(populate_existing=True)
        )
        for row in rows:
            by_id[stored_id(row)] = row
            if row.spoolman_filament_id is not None:
                by_spool.setdefault(row.spoolman_filament_id, []).append(row)
    chosen = []
    for choice in assignments:
        row, feed = None, None
        if isinstance(choice, InventorySupply):
            row = by_id.get(choice.filament_profile_id)
            if row is None:
                raise _incompatible()
        elif isinstance(choice, FeedSupply):
            slot = feeds[choice.feed_id]
            feed = _feed(slot)
            if slot.spool_id and slot.spool_filament_id:
                matches = by_spool.get(slot.spool_filament_id, [])
                if len(matches) == 1:
                    row = matches[0]
        chosen.append(
            MaterialTarget(
                feed=feed,
                filament=_profile_price(row, profile) if row else None,
            )
        )
    return tuple(chosen)


def _targets(
    session: Session, user: User, config: SliceConfiguration, profile: SliceProfile
) -> tuple[SliceTarget | None, tuple[MaterialTarget, ...]]:
    machine = None
    if config.printer_id is not None:
        printer_rbac.require_printer_role(
            session, user, config.printer_id, PrinterRole.VIEW
        )
        choices = _machines(session, user, config.printer_id)
        if len(choices) != 1 or not choices[0].accepts(profile):
            raise _incompatible()
        machine = choices[0]
    primary, *others = _material_targets(session, machine, config, profile)
    if machine is None and not primary.filament:
        return None, tuple(others)
    linked = machine.profile if machine else None
    target = SliceTarget(
        printer_name=machine.printer.name if machine else None,
        printer_profile_id=linked.id if linked else None,
        expenses=PrinterExpenses.model_validate(linked.expenses)
        if linked and linked.expenses
        else None,
        feed=primary.feed,
        filament=primary.filament,
    )
    return target, tuple(others)


def _check_features(
    config: SliceConfiguration, catalog: Catalog, profile: SliceProfile
) -> None:
    if config.required_capabilities().difference(catalog.capabilities):
        raise _incompatible()
    if any(
        plate.settings.layer_height not in profile.layer_heights_mm
        or not profile.supports_expert(plate.settings.expert)
        for plate in config.layouts()
    ):
        raise _incompatible()
    profiles = {item.id: item for item in catalog.profiles}
    for slot in config.filaments:
        material = profiles.get(slot.profile_id)
        if not material or material.sha256 != slot.profile_sha256:
            raise OperationError("slicing_profile_changed", kind=ErrorKind.CONFLICT)
        if (
            not material.multicolor
            or material.palette_compatibility_sha256
            != profile.palette_compatibility_sha256
            or any(
                not material.supports_expert(plate.settings.expert)
                for plate in config.layouts()
            )
            or material.machine != profile.machine
            or material.machine_model != profile.machine_model
            or material.bed != profile.bed
            or material.nozzle_mm != profile.nozzle_mm
            or material.process != profile.process
            or material.filament_diameter_mm != profile.filament_diameter_mm
            or normalise(material.material) != normalise(profile.material)
        ):
            raise _incompatible()


def plan(session: Session, user: User, item: SliceInput, catalog: Catalog) -> SlicePlan:
    config = item.configuration
    if config.provider_sha256 != catalog.identity.provider_sha256:
        raise OperationError("slicing_stale", kind=ErrorKind.CONFLICT)
    profile = next(
        (row for row in catalog.profiles if row.id == config.profile_id), None
    )
    if (
        config.engine_id != catalog.identity.id
        or profile is None
        or profile.sha256 != config.profile_sha256
    ):
        raise OperationError("slicing_profile_changed", kind=ErrorKind.CONFLICT)
    _check_features(config, catalog, profile)
    target, additional = _targets(session, user, config, profile)
    return SlicePlan(
        **item.model_dump(),
        engine=catalog.identity,
        profile=profile,
        target=target,
        additional_materials=additional,
        warnings=(
            *(item.project.warnings if item.project else ()),
            *(
                ("browser_generated",)
                if catalog.identity.execution == "browser"
                else ()
            ),
        ),
        currency=runtime_config.currency(session),
    )
