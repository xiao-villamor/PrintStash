"""Shared arrange for the fleet-service suite.

Routing decisions are made against a *snapshot*, not against live rows, so every
file here follows the same rhythm: change the fleet, rebuild the snapshot, ask
again. `snapshot_for` exists so that step reads as one line and never gets
skipped — asking with a stale snapshot returns the previous answer, which looks
like a routing bug and is not.

The material helpers mirror the ones under `modules/printing/materials/`, deliberately
duplicated rather than shared: a fleet test wants "this printer is loaded with
X", and reaching across into another suite's conftest for it couples two
directories that otherwise have nothing to say to each other.
"""

from __future__ import annotations

from typing import Any

import pytest
from sqlmodel import Session

from app.db.models import File, MaterialSource, Printer, PrinterStatus, User
from app.modules.printing import fleet, materials
from app.schemas.materials import (
    ManualMaterialStateUpdate,
    MaterialSlotWrite,
    MaterialToolWrite,
)
from tests.factories import (
    a_gcode_artifact,
    build_material_requirement,
    build_material_slot,
    build_metadata,
    build_model,
    build_printer,
    build_user,
)
from tests.factories.printable import build_free_printer, build_printable


@pytest.fixture
def operator(db_session: Session) -> User:
    return build_user(db_session, "material-operator", superuser=True)


@pytest.fixture
def printer(db_session: Session) -> Printer:
    return build_printer(
        db_session,
        name="Fleet printer",
        moonraker_url="http://fleet-printer",
        status=PrinterStatus.READY,
    )


@pytest.fixture
def artifact(db_session: Session) -> File:
    """A plain G-code artifact with no material requirements."""
    return a_gcode_artifact(db_session, "Queue cube")


@pytest.fixture
def pla_artifact(db_session: Session) -> File:
    return requiring(db_session, material="PLA", nozzle=0.4)


def requiring(
    session: Session,
    *,
    material: str = "PLA",
    nozzle: float = 0.4,
    name: str = "Queue cube",
) -> File:
    """A G-code artifact whose slicer metadata and requirement rows agree."""
    file = a_gcode_artifact(session, name)
    build_metadata(session, file, material_type=material, nozzle_diameter_mm=nozzle)
    build_material_requirement(session, file, material_type=material)
    return file


def load_manual_state(
    session: Session,
    printer: Printer,
    user: User,
    *,
    material: str = "PLA",
    nozzle: float | None = 0.4,
    color: str | None = "#FF0000",
) -> None:
    """Record what an operator says is loaded, through the service."""
    materials.replace_manual_state(
        session,
        int(printer.id),
        ManualMaterialStateUpdate(
            tools=[
                MaterialToolWrite(
                    tool_key="tool0", label="Tool 0", nozzle_diameter_mm=nozzle
                )
            ],
            slots=[
                MaterialSlotWrite(
                    slot_key="slot0",
                    label="Main spool",
                    tool_key="tool0",
                    state="loaded",
                    material_type=material,
                    color_hex=color,
                )
            ],
        ),
        user,
    )


def evidence_for(session: Session, file: File, printer: Printer) -> str:
    """What the browser sends back once a person has accepted the mismatch."""
    evidence = materials.compatibility_for_printer(
        session, int(file.id), int(printer.id)
    ).compatibility_confirmation
    assert evidence is not None
    return evidence


@pytest.fixture
def mk4(db_session: Session) -> Printer:
    return build_free_printer(db_session, "Prusa")


@pytest.fixture
def voron(db_session: Session) -> Printer:
    return build_free_printer(db_session, "Voron", machine="Voron 2.4")


@pytest.fixture
def voron_gcode(db_session: Session, voron: Printer) -> File:
    """A G-code sliced for the Voron, while the fleet has one."""
    return build_printable(
        db_session, build_model(db_session, "Voron part"), machine="Voron 2.4"
    )


def with_cfs(session: Session, printer: Printer, **slot: Any) -> Printer:
    """Connect a CFS with a loaded PLA slot and a loaded PETG slot."""
    for letter, material in (("A", "PLA"), ("B", "PETG")):
        build_material_slot(
            session,
            printer,
            slot_key=f"creality_cfs:1:{letter}",
            source=MaterialSource.CREALITY_CFS,
            material_type=material,
            **slot,
        )
    return printer


def snapshot_for(session: Session, file: File) -> fleet.RoutingSnapshot:
    """The routing snapshot as of now, for *file*.

    Routing reads this rather than the live rows, so it must be rebuilt after
    every change the test makes. Reusing a stale one returns the previous answer,
    which reads as a routing bug in the assertion rather than as a stale fixture.
    """
    return fleet.build_routing_snapshot(session, {int(file.id)})


def drain(session: Session, printer: Printer) -> None:
    printer.drain_mode = True
    session.add(printer)
    session.commit()
