"""Reporting what is loaded in a printer, and how much to trust it.

Two sources describe the same slots. An operator can say what they loaded, and
some providers report it themselves (Bambu's AMS, Moonraker via Spoolman). They
disagree, and the resolution is not symmetric: a provider reading beats a manual
one, because the machine can see the spool and the operator is remembering.

But a provider reading is only worth more while it is *current*. A printer that
went offline is still carrying the last thing it reported, and somebody may have
changed the spool since — so a reading older than the printer's own last update
is marked stale, and every compatibility check downstream reads stale as
`unknown` rather than as fact. That single flag is what stops an offline printer
from confidently refusing or accepting a job on a spool nobody has seen.

`confidence` is the same judgement exposed to the UI, so an operator can see
whether the answer came from the machine or from a human.
"""

from __future__ import annotations

import pytest
from sqlalchemy import event
from sqlalchemy.orm import ORMExecuteState
from sqlmodel import Session, select

from app.db.models import (
    MaterialSource,
    Printer,
    PrinterStatus,
    PrinterTool,
    User,
)
from app.db.session import get_session_factory
from app.modules.printing import materials
from tests.factories import build_material_slot, build_printer, build_printer_tool
from tests.integration.modules.printing.materials.conftest import load_manual_state


class TestReadMaterialState:
    def test_projects_the_default_tool_without_persisting_it(
        self, db_session: Session, printer: Printer
    ) -> None:
        printer_id = int(printer.id)
        state = materials.read_material_state(db_session, printer_id)
        build_printer(db_session, name="Unrelated printer")

        assert [(tool.tool_key, tool.label, tool.source) for tool in state.tools] == [
            ("tool0", "Tool 0", MaterialSource.MANUAL)
        ]
        assert state.tools[0].nozzle_diameter_mm is None
        assert state.slots == []
        with get_session_factory().session() as reader:
            assert (
                reader.exec(
                    select(PrinterTool).where(PrinterTool.printer_id == printer_id)
                ).all()
                == []
            )

    @pytest.mark.usefixtures("threaded_hub_db")
    def test_allows_a_manual_save_during_the_first_read(
        self, db_session: Session, printer: Printer, operator: User
    ) -> None:
        printer_id = int(printer.id)
        operator_id = int(operator.id)
        original_version = printer.updated_at
        wrote_manual_tool = False

        def save_after_initial_tool_read(statement: ORMExecuteState):
            nonlocal wrote_manual_tool
            if wrote_manual_tool or "printer_tools" not in str(statement.statement):
                return None
            # Reproduce the ordering from the race without sharing a connection
            # or asking the scheduler to pause the reader at the right moment.
            frozen = statement.invoke_statement().freeze()
            with get_session_factory().session() as writer:
                load_manual_state(
                    writer,
                    writer.get_one(Printer, printer_id),
                    writer.get_one(User, operator_id),
                    nozzle=0.6,
                )
            wrote_manual_tool = True
            return frozen()

        event.listen(
            db_session, "do_orm_execute", save_after_initial_tool_read, retval=True
        )
        try:
            state = materials.read_material_state(db_session, printer_id)
        finally:
            event.remove(db_session, "do_orm_execute", save_after_initial_tool_read)

        assert wrote_manual_tool
        assert state.updated_at == original_version
        assert [tool.tool_key for tool in state.tools] == ["tool0"]
        assert state.tools[0].nozzle_diameter_mm is None
        assert state.slots == []
        with get_session_factory().session() as reader:
            current = materials.read_material_state(reader, printer_id)
            [saved_tool] = reader.exec(
                select(PrinterTool).where(PrinterTool.printer_id == printer_id)
            ).all()
        assert saved_tool.nozzle_diameter_mm == 0.6
        assert current.updated_at > original_version
        assert [tool.nozzle_diameter_mm for tool in current.tools] == [0.6]
        assert [slot.material_type for slot in current.slots] == ["PLA"]

    @pytest.mark.usefixtures("threaded_hub_db")
    def test_reads_persisted_material_state_without_replacing_cached_objects(
        self, db_session: Session, printer: Printer, operator: User
    ) -> None:
        printer_id = int(printer.id)
        operator_id = int(operator.id)
        cached_tool = build_printer_tool(db_session, printer, label="Old tool")
        previous_version = printer.updated_at
        assert cached_tool.nozzle_diameter_mm == 0.4
        with get_session_factory().session() as writer:
            load_manual_state(
                writer,
                writer.get_one(Printer, printer_id),
                writer.get_one(User, operator_id),
                nozzle=0.6,
            )

        current = materials.read_material_state(db_session, printer_id)

        assert current.updated_at > previous_version
        assert [tool.nozzle_diameter_mm for tool in current.tools] == [0.6]
        assert [slot.material_type for slot in current.slots] == ["PLA"]
        assert printer.updated_at == previous_version
        assert cached_tool.nozzle_diameter_mm == 0.4

    @pytest.mark.parametrize(
        ("stale", "manual_label", "expected"),
        [
            pytest.param(
                False, None, ["Provider tool", "Tool 1"], id="provider-current"
            ),
            pytest.param(
                True, None, ["Tool 0", "Provider tool", "Tool 1"], id="provider-stale"
            ),
            pytest.param(
                True,
                "Saved tool",
                ["Saved tool", "Provider tool", "Tool 1"],
                id="manual-saved",
            ),
        ],
    )
    def test_uses_the_effective_default_in_tool_order(
        self, db_session: Session, printer: Printer, stale, manual_label, expected
    ) -> None:
        build_printer_tool(db_session, printer, tool_key="tool1")
        build_printer_tool(
            db_session,
            printer,
            source=MaterialSource.BAMBU_AMS,
            label="Provider tool",
            observed_at=None if stale else printer.updated_at,
        )
        if manual_label:
            build_printer_tool(db_session, printer, label=manual_label)

        state = materials.read_material_state(db_session, int(printer.id))

        assert [tool.label for tool in state.tools] == expected

    def test_reports_what_the_operator_recorded(
        self, db_session: Session, printer: Printer, operator: User
    ) -> None:
        load_manual_state(db_session, printer, operator, material="ABS")

        state = materials.read_material_state(db_session, int(printer.id))

        assert [slot.material_type for slot in state.slots] == ["ABS"]
        assert state.slots[0].source == MaterialSource.MANUAL

    def test_prefers_a_reading_the_provider_made_itself(
        self, db_session: Session, printer: Printer, operator: User
    ) -> None:
        load_manual_state(db_session, printer, operator, material="ABS")
        build_printer_tool(
            db_session, printer, label="Provider tool", source=MaterialSource.BAMBU_AMS
        )
        build_material_slot(
            db_session,
            printer,
            slot_key="slot0",
            label="Provider feed",
            source=MaterialSource.BAMBU_AMS,
            material_type="PLA",
        )

        state = materials.read_material_state(db_session, int(printer.id))

        # The machine can see the spool; the operator is remembering. Shadowing
        # rather than merging matters because a merged view would show two slots
        # for one physical position.
        assert [row.label for row in state.tools] == ["Provider tool"]
        assert [row.label for row in state.slots] == ["Provider feed"]

    def test_marks_a_provider_reading_as_provider_reported(
        self, db_session: Session, printer: Printer
    ) -> None:
        build_printer_tool(db_session, printer, source=MaterialSource.BAMBU_AMS)
        build_material_slot(db_session, printer, source=MaterialSource.BAMBU_AMS)

        state = materials.read_material_state(db_session, int(printer.id))

        assert state.slots[0].confidence == "provider_reported"

    def test_marks_a_provider_reading_stale_while_the_printer_is_offline(
        self, db_session: Session
    ) -> None:
        offline = build_printer(
            db_session,
            name="Telemetry",
            moonraker_url="http://telemetry",
            status=PrinterStatus.OFFLINE,
        )
        build_printer_tool(
            db_session, offline, source=MaterialSource.MOONRAKER_SPOOLMAN
        )
        build_material_slot(
            db_session, offline, source=MaterialSource.MOONRAKER_SPOOLMAN
        )

        state = materials.read_material_state(db_session, int(offline.id))

        # Somebody may have changed the spool while the printer was unreachable.
        # Downstream, stale reads as `unknown` rather than as fact.
        assert state.slots[0].stale is True

    def test_trusts_the_reading_again_once_the_printer_reconnects(
        self, db_session: Session
    ) -> None:
        printer = build_printer(
            db_session,
            name="Telemetry",
            moonraker_url="http://telemetry",
            status=PrinterStatus.OFFLINE,
        )
        build_printer_tool(
            db_session, printer, source=MaterialSource.MOONRAKER_SPOOLMAN
        )
        build_material_slot(
            db_session, printer, source=MaterialSource.MOONRAKER_SPOOLMAN
        )

        printer.status = PrinterStatus.READY
        db_session.add(printer)
        db_session.commit()

        state = materials.read_material_state(db_session, int(printer.id))
        assert state.slots[0].stale is False

    @pytest.mark.parametrize("status", [PrinterStatus.READY, PrinterStatus.OFFLINE])
    @pytest.mark.parametrize("number", [None, 7])
    def test_projects_legacy_moonraker_reference(
        self,
        db_session: Session,
        printer: Printer,
        status: PrinterStatus,
        number: int | None,
    ) -> None:
        printer.status = status
        db_session.add(printer)
        legacy = build_material_slot(
            db_session,
            printer,
            source=MaterialSource.MOONRAKER_SPOOLMAN,
            slot_key="tool0",
            tool_key="tool0",
            label="Moonraker active spool",
            spool_id=number,
            spool_name="A catalog label",
            spool_filament_id=70,
            material_type="PLA",
            material_brand="A catalog vendor",
            color_hex="#FF0000",
        )

        [slot] = materials.read_material_state(db_session, int(printer.id)).slots

        assert slot.observed_at == legacy.observed_at
        assert slot.stale is (status == PrinterStatus.OFFLINE)
        assert slot.source == MaterialSource.MOONRAKER_SPOOLMAN
        assert slot.confidence == "externally_tracked"
        assert (slot.slot_key, slot.tool_key, slot.label) == (
            "tool0",
            "tool0",
            legacy.label,
        )
        assert slot.state == "unknown"
        assert slot.external_spool_id == number
        assert (slot.spool_id, slot.spool_name, slot.spool_filament_id) == (None,) * 3
        assert (slot.material_type, slot.material_brand, slot.color_hex) == (None,) * 3

    def test_preserves_same_key_manual_feed_with_moonraker_reference(
        self, db_session: Session, printer: Printer, operator: User
    ) -> None:
        load_manual_state(db_session, printer, operator, material="ABS")
        build_material_slot(
            db_session, printer, source=MaterialSource.MOONRAKER_SPOOLMAN, spool_id=7
        )

        slots = materials.read_material_state(db_session, int(printer.id)).slots

        assert {(slot.source, slot.material_type) for slot in slots} == {
            (MaterialSource.MANUAL, "ABS"),
            (MaterialSource.MOONRAKER_SPOOLMAN, None),
        }

    @pytest.mark.parametrize("status", [PrinterStatus.READY, PrinterStatus.OFFLINE])
    def test_projects_qidi_box_occupancy_with_a_filaman_reference(
        self, db_session: Session, printer: Printer, status: PrinterStatus
    ) -> None:
        printer.status = status
        db_session.add(printer)
        for position, (state, number) in enumerate(
            (("loaded", 7), ("empty", None), ("unknown", None)), start=1
        ):
            build_material_slot(
                db_session,
                printer,
                source=MaterialSource.QIDI_BOX,
                slot_key=f"qidi_box:0:{position}",
                label=f"Box 1 slot {position}",
                state=state,
                material_type=None,
                spool_id=number,
            )

        slots = materials.read_material_state(db_session, int(printer.id)).slots

        assert [
            (slot.slot_key, slot.state, slot.external_spool_id, slot.spool_id)
            for slot in slots
        ] == [
            ("qidi_box:0:1", "loaded", 7, None),
            ("qidi_box:0:2", "empty", None, None),
            ("qidi_box:0:3", "unknown", None, None),
        ]
        assert {slot.confidence for slot in slots} == {"provider_reported"}
        assert {slot.stale for slot in slots} == {status == PrinterStatus.OFFLINE}

    @pytest.mark.parametrize("status", [PrinterStatus.READY, PrinterStatus.OFFLINE])
    def test_projects_a_cfs_slot_with_its_reported_material(
        self, db_session: Session, printer: Printer, status: PrinterStatus
    ) -> None:
        printer.status = status
        db_session.add(printer)
        build_material_slot(
            db_session,
            printer,
            source=MaterialSource.CREALITY_CFS,
            slot_key="creality_cfs:1:A",
            material_type="PLA",
            color_hex="#9EA7AE",
        )

        (slot,) = materials.read_material_state(db_session, int(printer.id)).slots

        assert (slot.state, slot.material_type, slot.color_hex) == (
            "loaded",
            "PLA",
            "#9EA7AE",
        )
        assert (slot.spool_id, slot.external_spool_id) == (None, None)
        assert slot.confidence == "provider_reported"
        assert slot.stale == (status == PrinterStatus.OFFLINE)

    def test_reports_a_printer_that_does_not_exist(self, db_session: Session) -> None:
        with pytest.raises(materials.MaterialStateError, match="printer_not_found"):
            materials.read_material_state(db_session, 999_999)
