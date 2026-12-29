"""A free printer and sliced Models that differ from it in one fact at a time."""

import json
from collections.abc import Mapping
from dataclasses import dataclass

from sqlmodel import Session

from app.db.models import (
    DerivativeKind,
    File,
    FilePlate,
    FilePlateMaterialRequirement,
    Model,
    Printer,
)

from ._support import save
from .library import build_file
from .ops import build_derivative
from .printers import (
    build_material_requirement,
    build_material_slot,
    build_printer,
    build_printer_tool,
)


@dataclass(frozen=True)
class SlicedPlate:
    material: str | None = "PLA"
    grams: float | None = 20.0
    seconds: int | None = 3600
    machine: str | None = "MK4"
    nozzle_mm: float | None = 0.4


def build_free_printer(
    session: Session,
    name: str = "Workhorse",
    *,
    machine: str | None = "MK4",
    materials: tuple[str, ...] = ("PLA",),
    nozzle_mm: float | None = 0.4,
    **overrides,
) -> Printer:
    """Idle, online and fully described, so a matching G-code can start on it."""
    printer = build_printer(session, name, model_name=machine, **overrides)
    if nozzle_mm is not None:
        build_printer_tool(session, printer, nozzle_diameter_mm=nozzle_mm)
    for index, material in enumerate(materials):
        build_material_slot(
            session, printer, slot_key=f"feed{index}", material_type=material
        )
    return printer


def build_printable(
    session: Session,
    model: Model,
    *,
    materials: tuple[str, ...] = ("PLA",),
    machine: str | None = "MK4",
    nozzle_mm: float | None = 0.4,
    seconds: int | None = 3600,
    grams: float | None = 20.0,
    **file,
) -> File:
    """One plain G-code Revision whose recorded facts match a free printer."""
    file.setdefault("filename", "part.gcode")
    row = build_file(
        session,
        model,
        metadata={
            "printer_model": machine,
            "nozzle_diameter_mm": nozzle_mm,
            "estimated_time_s": seconds,
            "filament_weight_g": grams,
        },
        **file,
    )
    for tool, material in enumerate(materials):
        build_material_requirement(
            session, row, tool_index=tool, material_type=material
        )
    return row


def build_printable_plates(
    session: Session, model: Model, plates: Mapping[int, SlicedPlate], **file
) -> File:
    """A sliced 3MF as its producer leaves it: facts per plate, none per file."""
    file.setdefault("filename", "set.gcode.3mf")
    row = build_file(session, model, **file)
    assert row.id is not None
    for number, plate in plates.items():
        saved = save(session, FilePlate(file_id=row.id, number=number, object_count=0))
        assert saved.id is not None
        save(
            session,
            FilePlateMaterialRequirement(
                plate_id=saved.id,
                tool_index=0,
                material_type=plate.material,
                used_g=plate.grams,
            ),
        )
    build_derivative(
        session,
        row,
        DerivativeKind.METADATA,
        output_json=json.dumps(
            {
                "plate_metadata": [
                    {
                        "number": number,
                        "metadata": {
                            "printer_model": plate.machine,
                            "nozzle_diameter_mm": plate.nozzle_mm,
                            "estimated_time_s": plate.seconds,
                            "filament_weight_g": plate.grams,
                        },
                    }
                    for number, plate in plates.items()
                ]
            }
        ),
    )
    return row
