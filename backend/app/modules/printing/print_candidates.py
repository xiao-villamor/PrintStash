"""Narrow a whole catalog to the Design Versions worth an exact readiness check.

``print_readiness`` decides; this only leaves out rows that cannot pass. The
spellings of each material and machine are read first, so SQL compares stored
values exactly and both sides agree on which spellings mean the same thing.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, replace

from sqlalchemy import ColumnElement, Select, and_, false, or_, select, true
from sqlmodel import Session, col

from app.db.models import (
    ArtifactMaterialRequirement,
    File,
    FilePlate,
    FilePlateMaterialRequirement,
    FileType,
    Metadata,
)
from app.db.scopes import live
from app.modules.printing.feed_fit import normalise
from app.modules.printing.materials import NOZZLE_TOLERANCE_MM
from app.modules.printing.print_readiness import (
    NOT_PRINTABLE,
    ReadyPrinter,
    shortest,
)
from app.modules.printing.printer_names import machine_key


@dataclass(frozen=True)
class Spellings:
    """How this catalog writes each material and machine name."""

    materials: tuple[str, ...]
    machines: tuple[str, ...]

    def naming(self, wanted: Iterable[str]) -> list[str]:
        keys = {"", *wanted}
        return [raw for raw in self.materials if normalise(raw) in keys]

    def built_for(self, keys: Iterable[str]) -> list[str]:
        known = set(keys)
        return [raw for raw in self.machines if machine_key(raw) in known]


@dataclass(frozen=True)
class _Setup:
    """What decides a match; identical printers ask the database once."""

    machines: frozenset[str]
    other_machines: frozenset[str]
    materials: frozenset[str]
    feeds_complete: bool
    nozzles: frozenset[float]
    free_for_s: int | None


def read_spellings(session: Session) -> Spellings:
    def distinct(column) -> set[str]:
        return {
            value
            for value in session.scalars(select(column).distinct())
            if value is not None
        }

    return Spellings(
        materials=tuple(
            distinct(col(ArtifactMaterialRequirement.material_type))
            | distinct(col(FilePlateMaterialRequirement.material_type))
        ),
        machines=tuple(distinct(col(Metadata.printer_model))),
    )


def _setups(printers: Iterable[ReadyPrinter]) -> list[_Setup]:
    return list(
        dict.fromkeys(
            _Setup(
                printer.machines,
                printer.other_machines,
                frozenset(feed.material for feed in printer.feeds),
                printer.feeds_complete,
                printer.nozzles,
                printer.free_for_s,
            )
            for printer in printers
        )
    )


def _nozzle_matches(nozzles: Iterable[float]) -> ColumnElement[bool]:
    size = col(Metadata.nozzle_diameter_mm)
    return or_(
        false(),
        *(
            size.between(value - NOZZLE_TOLERANCE_MM, value + NOZZLE_TOLERANCE_MM)
            for value in sorted(nozzles)
        ),
    )


def _own_filament(*conditions: ColumnElement[bool]) -> ColumnElement[bool]:
    return (
        select(col(ArtifactMaterialRequirement.id))
        .where(col(ArtifactMaterialRequirement.file_id) == col(File.id), *conditions)
        .correlate(File)
        .exists()
    )


def _plate_filament(*conditions: ColumnElement[bool]) -> ColumnElement[bool]:
    return (
        select(col(FilePlateMaterialRequirement.plate_id))
        .where(
            col(FilePlateMaterialRequirement.plate_id) == col(FilePlate.id),
            *conditions,
        )
        .correlate(FilePlate)
        .exists()
    )


def _files_with_plate(*conditions: ColumnElement[bool]) -> ColumnElement[bool]:
    return col(File.id).in_(select(col(FilePlate.file_id)).where(*conditions))


def _certain(
    setup: _Setup, spellings: Spellings, within_s: int | None
) -> ColumnElement[bool]:
    """Every fact a start needs is recorded and fits, before amounts.

    A sliced archive records a fact for the whole file only when its plates
    agree, so there an absent one leaves the plate to the exact check.
    """
    model = col(Metadata.printer_model)
    nozzle = col(Metadata.nozzle_diameter_mm)
    seconds = col(Metadata.estimated_time_s)
    fits_machine = model.in_(spellings.built_for(setup.machines))
    fits_nozzle = _nozzle_matches(setup.nozzles)
    fits_time = true() if within_s is None else seconds <= within_s
    loaded = [raw for raw in spellings.naming(setup.materials) if normalise(raw)]
    own = col(ArtifactMaterialRequirement.material_type)
    of_plate = col(FilePlateMaterialRequirement.material_type)
    return or_(
        and_(
            fits_machine,
            fits_nozzle,
            fits_time,
            _own_filament(own.in_(loaded)),
            ~_own_filament(or_(own.is_(None), own.not_in(loaded))),
        ),
        and_(
            or_(model.is_(None), fits_machine),
            or_(nozzle.is_(None), fits_nozzle),
            or_(seconds.is_(None), fits_time),
            _files_with_plate(
                _plate_filament(of_plate.in_(loaded)),
                ~_plate_filament(or_(of_plate.is_(None), of_plate.not_in(loaded))),
            ),
        ),
    )


def _possible(
    setup: _Setup, spellings: Spellings, within_s: int | None
) -> ColumnElement[bool]:
    """Nothing recorded rules this printer out."""
    model = col(Metadata.printer_model)
    nozzle = col(Metadata.nozzle_diameter_mm)
    seconds = col(Metadata.estimated_time_s)
    conditions = [
        or_(model.is_(None), model.not_in(spellings.built_for(setup.other_machines)))
    ]
    if setup.nozzles:
        conditions.append(or_(nozzle.is_(None), _nozzle_matches(setup.nozzles)))
    if within_s is not None:
        conditions.append(or_(seconds.is_(None), seconds <= within_s))
    if setup.feeds_complete:
        usable = spellings.naming(setup.materials)
        own = col(ArtifactMaterialRequirement.material_type)
        of_plate = col(FilePlateMaterialRequirement.material_type)
        conditions += [
            ~_own_filament(own.not_in(usable)),
            or_(
                ~_files_with_plate(),
                _files_with_plate(~_plate_filament(of_plate.not_in(usable))),
            ),
        ]
    return and_(*conditions)


def _versions(condition: ColumnElement[bool]) -> Select:
    return (
        select(col(File.design_version_id))
        .outerjoin(Metadata, col(Metadata.file_id) == col(File.id))
        .where(
            live(File),
            col(File.file_type) == FileType.GCODE,
            col(File.design_version_id).is_not(None),
            or_(
                col(File.revision_status).is_(None),
                col(File.revision_status).not_in(NOT_PRINTABLE),
            ),
            condition,
        )
    )


type _Rule = Callable[[_Setup, Spellings, int | None], ColumnElement[bool]]


def _any_setup(
    rule: _Rule,
    printers: Sequence[ReadyPrinter],
    spellings: Spellings,
    within_s: int | None,
) -> Select:
    return _versions(
        or_(
            false(),
            *(
                rule(setup, spellings, shortest(within_s, setup.free_for_s))
                for setup in _setups(printers)
            ),
        )
    )


def certain_versions(
    printers: Sequence[ReadyPrinter], spellings: Spellings, within_s: int | None
) -> Select:
    """Design Versions that can be ready; no other one can."""
    return _any_setup(_certain, printers, spellings, within_s)


def possible_versions(
    printers: Sequence[ReadyPrinter], spellings: Spellings, within_s: int | None
) -> Select:
    """Design Versions with a Revision that no recorded fact rules out."""
    return _any_setup(_possible, printers, spellings, within_s)


def any_material(printers: Sequence[ReadyPrinter]) -> list[ReadyPrinter]:
    """The same printers, as if every material were loaded."""
    return [replace(printer, feeds_complete=False) for printer in printers]
