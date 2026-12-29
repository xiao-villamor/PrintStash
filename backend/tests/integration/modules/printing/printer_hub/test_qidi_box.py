"""A Moonraker printer with a QIDI Box records each Box slot as a provider feed.

Klipper sends only the changed top-level fields of an object, so a later frame
can carry the Box without its slot count. The client merges the frames, and the
hub keeps the Box beside Moonraker's active-spool reference.
"""

from __future__ import annotations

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

_LISTED = ["multi_color_controller", "save_variables"]


@pytest.fixture
def printer(db_session: Session) -> Printer:
    return build_printer(db_session, name="QIDI Plus4", moonraker_url="http://qidi")


def _box(*inserted: int, online: int = 1) -> dict[str, int]:
    return {
        "box0_is_online": online,
        **{f"box0_box_inserted_{index}": value for index, value in enumerate(inserted)},
    }


def _box_rows(session: Session) -> list[tuple[str, MaterialSlotState, int | None]]:
    session.expire_all()
    return [
        (row.slot_key, row.state, row.spool_id)
        for row in session.exec(
            select(PrinterMaterialSlot)
            .where(PrinterMaterialSlot.source == MaterialSource.QIDI_BOX)
            .order_by(PrinterMaterialSlot.slot_key)
        )
    ]


class TestQidiBoxFeeds:
    def test_records_the_box_beside_the_active_spool_reference(
        self, station_frame: StationFrames, printer: Printer, db_session: Session
    ) -> None:
        station_frame(
            printer,
            {
                "print_stats": {"state": "standby"},
                "multi_color_controller": {"box_count": 1, "box": _box(1, 0, 1, 1)},
                "save_variables": {"variables": {"spool_slot0": 12, "spool_slot1": 4}},
                "material_slots": [
                    {
                        "slot_key": "tool0",
                        "label": "Moonraker active spool",
                        "tool_key": "tool0",
                        "state": "loaded",
                        "external_spool_id": 12,
                    }
                ],
            },
            listed=_LISTED,
        )

        assert _box_rows(db_session) == [
            ("qidi_box:0:1", MaterialSlotState.LOADED, 12),
            ("qidi_box:0:2", MaterialSlotState.EMPTY, None),
            ("qidi_box:0:3", MaterialSlotState.LOADED, None),
            ("qidi_box:0:4", MaterialSlotState.LOADED, None),
        ]
        rows = db_session.exec(select(PrinterMaterialSlot)).all()
        assert {row.source for row in rows} == {
            MaterialSource.QIDI_BOX,
            MaterialSource.MOONRAKER_SPOOLMAN,
        }
        assert all(row.tool_key is None for row in rows if row.slot_key != "tool0")

    def test_a_partial_frame_updates_the_merged_box(
        self, station_frame: StationFrames, printer: Printer, db_session: Session
    ) -> None:
        station_frame(
            printer,
            {
                "multi_color_controller": {"box_count": 1, "box": _box(1, 1, 0, 0)},
                "save_variables": {"variables": {"spool_slot1": 8}},
            },
            listed=_LISTED,
        )

        station_frame(printer, {"multi_color_controller": {"box": _box(0, 1, 0, 1)}})

        assert _box_rows(db_session) == [
            ("qidi_box:0:1", MaterialSlotState.EMPTY, None),
            ("qidi_box:0:2", MaterialSlotState.LOADED, 8),
            ("qidi_box:0:3", MaterialSlotState.EMPTY, None),
            ("qidi_box:0:4", MaterialSlotState.LOADED, None),
        ]

    def test_an_unchanged_report_does_not_rewrite_the_box(
        self, station_frame: StationFrames, printer: Printer, db_session: Session
    ) -> None:
        report = {"multi_color_controller": {"box_count": 1, "box": _box(1, 1, 1, 1)}}
        station_frame(printer, report, listed=_LISTED)
        db_session.expire_all()
        first = {
            row.slot_key: row.observed_at
            for row in db_session.exec(select(PrinterMaterialSlot))
        }

        station_frame(printer, {"multi_color_controller": {"operation": {"step": 3}}})

        db_session.expire_all()
        assert {
            row.slot_key: row.observed_at
            for row in db_session.exec(select(PrinterMaterialSlot))
        } == first

    def test_a_disconnected_box_removes_its_slots(
        self, station_frame: StationFrames, printer: Printer, db_session: Session
    ) -> None:
        station_frame(
            printer,
            {"multi_color_controller": {"box_count": 1, "box": _box(1, 1, 1, 1)}},
            listed=_LISTED,
        )

        station_frame(printer, {"multi_color_controller": {"box_count": 0}})

        assert _box_rows(db_session) == []

    def test_a_layout_it_cannot_read_leaves_the_slots_stale(
        self, station_frame: StationFrames, printer: Printer, db_session: Session
    ) -> None:
        station_frame(
            printer,
            {"multi_color_controller": {"box_count": 1, "box": _box(1, 1, 1, 1)}},
            listed=_LISTED,
        )

        station_frame(printer, {"multi_color_controller": {"box_count": 5}})

        rows = db_session.exec(
            select(PrinterMaterialSlot).execution_options(populate_existing=True)
        ).all()
        assert [row.observed_at for row in rows] == [None] * 4

    def test_saved_variables_without_a_box_record_nothing(
        self, station_frame: StationFrames, printer: Printer, db_session: Session
    ) -> None:
        station_frame(
            printer,
            {"save_variables": {"variables": {"spool_slot0": 5}}},
            listed=_LISTED,
        )

        assert db_session.exec(select(PrinterMaterialSlot)).all() == []

    def test_records_the_box_on_the_connection_that_follows_enabling_sync(
        self, station_frame: StationFrames, printer: Printer, db_session: Session
    ) -> None:
        printer.provider_material_sync_enabled = False
        db_session.add(printer)
        db_session.commit()

        report = {"multi_color_controller": {"box_count": 1, "box": _box(1, 1, 1, 1)}}
        station_frame(printer, report, listed=_LISTED)
        assert _box_rows(db_session) == []

        printer.provider_material_sync_enabled = True
        db_session.add(printer)
        db_session.commit()
        station_frame(printer, report, listed=_LISTED)

        assert len(_box_rows(db_session)) == 4
