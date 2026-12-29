"""A Moonraker printer with a Creality CFS records each slot as a provider feed.

Klipper sends only the units that changed, so the client merges its reports.
"""

from __future__ import annotations

from typing import Any

import pytest
from sqlmodel import Session, select

from app.db.models import (
    MaterialSlotState,
    MaterialSource,
    Printer,
    PrinterMaterialSlot,
)
from tests.factories import build_printer

from .conftest import StationFrames

_LOADED = MaterialSlotState.LOADED
_UNKNOWN = MaterialSlotState.UNKNOWN


@pytest.fixture
def printer(db_session: Session) -> Printer:
    return build_printer(db_session, name="Creality K2", moonraker_url="http://k2")


def _unit(*vender: str, state: str = "connect") -> dict[str, Any]:
    return {
        "state": state,
        "vender": list(vender),
        "color_value": ["0000000", "0FFFFFF", "09EA7AE", "0FF37AF"],
        "material_type": ["000001", "000001", "101001", "101001"],
    }


_MATERIALS = [
    ["000001", "0000000", ["T1A", "T1B"], "PLA"],
    ["101001", "09EA7AE", ["T1C", "T1D"], "PETG"],
]


def _rows(session: Session) -> list[PrinterMaterialSlot]:
    session.expire_all()
    return list(
        session.exec(select(PrinterMaterialSlot).order_by(PrinterMaterialSlot.slot_key))
    )


class TestCrealityCfsFeeds:
    def test_records_what_each_slot_holds(
        self, station_frame: StationFrames, printer: Printer, db_session: Session
    ) -> None:
        station_frame(
            printer,
            {
                "box": dict(
                    same_material=_MATERIALS,
                    T1=_unit("unknown", "none", "unknown", "none"),
                )
            },
            listed=["box"],
        )

        rows = _rows(db_session)
        assert {row.source for row in rows} == {MaterialSource.CREALITY_CFS}
        assert [
            (row.slot_key, row.state, row.material_type, row.color_hex) for row in rows
        ] == [
            ("creality_cfs:1:A", _LOADED, "PLA", "#000000"),
            ("creality_cfs:1:B", _UNKNOWN, None, None),
            ("creality_cfs:1:C", _LOADED, "PETG", "#9EA7AE"),
            ("creality_cfs:1:D", _UNKNOWN, None, None),
        ]

    def test_a_recorded_slot_names_no_spool(
        self, station_frame: StationFrames, printer: Printer, db_session: Session
    ) -> None:
        station_frame(
            printer,
            {"box": dict(same_material=_MATERIALS, T1=_unit(*["unknown"] * 4))},
            listed=["box"],
        )

        assert [(row.spool_id, row.tool_key) for row in _rows(db_session)] == [
            (None, None)
        ] * 4

    def test_a_partial_frame_keeps_the_other_unit(
        self, station_frame: StationFrames, printer: Printer, db_session: Session
    ) -> None:
        station_frame(
            printer,
            {
                "box": dict(
                    same_material=_MATERIALS,
                    T1=_unit(*["unknown"] * 4),
                    T2=_unit(*["unknown"] * 4),
                )
            },
            listed=["box"],
        )

        station_frame(
            printer, {"box": dict(T2=_unit("none", "unknown", "unknown", "unknown"))}
        )

        assert [(row.state, row.material_type) for row in _rows(db_session)] == [
            (_LOADED, "PLA"),
            (_LOADED, "PLA"),
            (_LOADED, "PETG"),
            (_LOADED, "PETG"),
            (_UNKNOWN, None),
            (_LOADED, "PLA"),
            (_LOADED, "PETG"),
            (_LOADED, "PETG"),
        ]

    def test_an_unchanged_report_does_not_rewrite_the_slots(
        self, station_frame: StationFrames, printer: Printer, db_session: Session
    ) -> None:
        unit = _unit(*["unknown"] * 4)
        station_frame(
            printer, {"box": dict(same_material=_MATERIALS, T1=unit)}, listed=["box"]
        )
        first = [row.observed_at for row in _rows(db_session)]

        station_frame(printer, {"box": dict(T1={**unit, "measuring_wheel": 12.5})})

        assert [row.observed_at for row in _rows(db_session)] == first

    def test_a_disconnected_unit_removes_its_slots(
        self, station_frame: StationFrames, printer: Printer, db_session: Session
    ) -> None:
        station_frame(
            printer,
            {"box": dict(same_material=_MATERIALS, T1=_unit(*["unknown"] * 4))},
            listed=["box"],
        )

        station_frame(printer, {"box": dict(T1=_unit(*["-1"] * 4, state="None"))})

        assert _rows(db_session) == []

    def test_records_the_slots_only_while_provider_sync_is_enabled(
        self, station_frame: StationFrames, printer: Printer, db_session: Session
    ) -> None:
        printer.provider_material_sync_enabled = False
        db_session.add(printer)
        db_session.commit()

        station_frame(
            printer,
            {"box": dict(same_material=_MATERIALS, T1=_unit(*["unknown"] * 4))},
            listed=["box"],
        )

        assert _rows(db_session) == []
