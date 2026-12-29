"""Persist operator declarations with full replacement or versioned merge.

Both modes validate manual facts and check the supplied version. Merge keeps
omitted manual rows, including fallbacks that provider readings can mask.
"""

from __future__ import annotations

from datetime import datetime

import pytest
from sqlalchemy import event
from sqlmodel import Session, select

from app.core.errors import OperationError
from app.db.models import (
    MaterialSource,
    Printer,
    PrinterMaterialSlot,
    PrinterRole,
    PrinterTool,
    User,
)
from app.db.session import get_session_factory
from app.modules.administration import runtime_config
from app.modules.printing import materials, spoolman_editing
from app.schemas.materials import (
    ManualMaterialStateUpdate,
    MaterialSlotWrite,
    MaterialToolWrite,
)
from tests.factories import (
    build_material_slot,
    build_printer,
    build_printer_tool,
    build_user,
    grant_printer_role,
)
from tests.integration.modules.printing.materials.conftest import load_manual_state


class TestReplaceManualState:
    @pytest.mark.usefixtures("threaded_hub_db")
    @pytest.mark.parametrize(
        "change", ["version", "inactive", "deleted", "demoted", "downgraded", "revoked"]
    )
    def test_releases_the_claim_when_live_authority_is_lost(
        self,
        db_session: Session,
        printer: Printer,
        change: str,
    ) -> None:
        operator = build_user(db_session, superuser=change == "demoted")
        grant = grant_printer_role(db_session, operator, printer)
        other_printer = build_printer(db_session)
        grant_printer_role(db_session, operator, other_printer)
        grant_printer_role(db_session, build_user(db_session), printer)
        printer_id, operator_id = int(printer.id), int(operator.id)
        expected = printer.updated_at
        with get_session_factory().session() as writer:
            actor = writer.get_one(User, operator_id)
            if change == "version":
                operator.auth_version += 1
            elif change == "inactive":
                operator.is_active = False
            elif change == "deleted":
                operator.deleted_at = expected
            elif change == "demoted":
                operator.is_superuser = False
                db_session.delete(grant)
            elif change == "downgraded":
                grant.role = PrinterRole.VIEW
            else:
                db_session.delete(grant)
            db_session.commit()

            with pytest.raises(OperationError, match="printer_permission_denied"):
                materials.replace_manual_state(
                    writer,
                    printer_id,
                    ManualMaterialStateUpdate(
                        mode="merge",
                        expected_updated_at=expected,
                        slots=[MaterialSlotWrite(slot_key="feed", label="Feed")],
                    ),
                    actor,
                )
            assert not writer.in_transaction()
            assert writer.get_one(Printer, printer_id).updated_at == expected

        with get_session_factory().session() as reader:
            current = materials.read_material_state(reader, printer_id)
            assert current.updated_at == expected
            assert current.slots == []

    def test_preserves_unedited_manual_observations(
        self, db_session: Session, printer: Printer, operator: User, monkeypatch
    ) -> None:
        before = datetime(2026, 1, 1)
        after = datetime(2026, 1, 2)
        tool = MaterialToolWrite(
            tool_key="tool0", label="Tool 0", nozzle_diameter_mm=0.4
        )
        first = MaterialSlotWrite(
            slot_key="first",
            label="First",
            tool_key="tool0",
            state="loaded",
            material_type="PLA",
        )
        second = MaterialSlotWrite(
            slot_key="second",
            label="Second",
            tool_key="tool0",
            state="loaded",
            material_type="ABS",
        )
        monkeypatch.setattr(materials, "utcnow", lambda: before)
        initial = materials.replace_manual_state(
            db_session,
            int(printer.id),
            ManualMaterialStateUpdate(tools=[tool], slots=[first, second]),
            operator,
        )
        monkeypatch.setattr(materials, "utcnow", lambda: after)
        updated = materials.replace_manual_state(
            db_session,
            int(printer.id),
            ManualMaterialStateUpdate(
                expected_updated_at=initial.updated_at,
                tools=[tool.model_copy(update={"nozzle_diameter_mm": 0.6})],
                slots=[
                    first.model_copy(update={"label": "Renamed"}),
                    second.model_copy(update={"material_type": "PETG"}),
                ],
            ),
            operator,
        )

        assert {slot.slot_key: slot.observed_at for slot in updated.slots} == {
            "first": before,
            "second": after,
        }

    @pytest.mark.parametrize(
        "change",
        [
            pytest.param({"state": "empty"}, id="state"),
            pytest.param({"tool_key": "tool1"}, id="tool"),
            pytest.param({"material_type": "PETG"}, id="type"),
            pytest.param({"material_brand": "After"}, id="brand"),
            pytest.param({"color_hex": "00FF00"}, id="color"),
            pytest.param({"spool_id": 8}, id="spool-id"),
            pytest.param({"spool_name": "After"}, id="spool-name"),
            pytest.param({"spool_filament_id": 4}, id="filament-id"),
        ],
    )
    def test_records_a_new_manual_observation_when_facts_change(
        self, db_session: Session, printer: Printer, operator: User, monkeypatch, change
    ) -> None:
        before = datetime(2026, 1, 1)
        after = datetime(2026, 1, 2)
        tools = [
            MaterialToolWrite(tool_key="tool0", label="Tool 0"),
            MaterialToolWrite(tool_key="tool1", label="Tool 1"),
        ]
        original = {
            "slot_key": "feed",
            "label": "Feed",
            "tool_key": "tool0",
            "state": "loaded",
            "material_type": "PLA",
            "material_brand": "Before",
            "color_hex": "FF0000",
            "spool_id": 7,
            "spool_name": "Before",
            "spool_filament_id": 3,
        }
        monkeypatch.setattr(materials, "utcnow", lambda: before)
        materials.replace_manual_state(
            db_session,
            int(printer.id),
            ManualMaterialStateUpdate(
                tools=tools, slots=[MaterialSlotWrite(**original)]
            ),
            operator,
        )
        monkeypatch.setattr(materials, "utcnow", lambda: after)
        updated = materials.replace_manual_state(
            db_session,
            int(printer.id),
            ManualMaterialStateUpdate(
                tools=tools, slots=[MaterialSlotWrite(**{**original, **change})]
            ),
            operator,
        )
        assert updated.slots[0].observed_at == after

    @pytest.mark.usefixtures("threaded_hub_db")
    def test_refuses_a_save_overtaken_by_another_writer(
        self, db_session: Session, printer: Printer, operator: User, monkeypatch
    ) -> None:
        printer_id, operator_id = int(printer.id), int(operator.id)
        expected = printer.updated_at
        wrote_first = False
        claim = materials._claim_manual_save

        def finish_first_writer(session, *args):
            nonlocal wrote_first
            if not wrote_first:
                wrote_first = True
                with get_session_factory().session() as writer:
                    load_manual_state(
                        writer,
                        writer.get_one(Printer, printer_id),
                        writer.get_one(User, operator_id),
                        material="PETG",
                    )
            return claim(session, *args)

        monkeypatch.setattr(materials, "_claim_manual_save", finish_first_writer)
        with get_session_factory().session() as losing_writer:
            actor = losing_writer.get_one(User, operator_id)
            with pytest.raises(
                materials.MaterialStateError, match="material_state_changed"
            ):
                materials.replace_manual_state(
                    losing_writer,
                    printer_id,
                    ManualMaterialStateUpdate(expected_updated_at=expected),
                    actor,
                )
            assert not losing_writer.in_transaction()

        assert wrote_first
        with get_session_factory().session() as reader:
            assert [
                slot.material_type
                for slot in materials.read_material_state(reader, printer_id).slots
            ] == ["PETG"]

    @pytest.mark.usefixtures("threaded_hub_db")
    @pytest.mark.parametrize(
        ("change", "code"),
        [
            ("target", "spool_selection_target_changed"),
            ("auth-version", "spool_selection_unverified"),
        ],
    )
    def test_refuses_a_spool_proof_overtaken_before_the_write(
        self,
        db_session: Session,
        printer: Printer,
        operator: User,
        change,
        code,
        monkeypatch,
    ) -> None:
        printer_id, operator_id = int(printer.id), int(operator.id)
        expected = printer.updated_at
        runtime_config.set_spoolman_config(db_session, base_url="http://first.invalid")
        runtime_config.set_spoolman_enabled(db_session, True)
        target = spoolman_editing.inventory_target(*spoolman_editing.read(db_session))
        payload = ManualMaterialStateUpdate.model_validate(
            {
                "expected_updated_at": expected,
                "slots": [
                    {
                        "slot_key": "feed",
                        "label": "Selected spool",
                        "spool_id": 7,
                        "spool_selection_target": target,
                    }
                ],
            }
        )
        changed_authority = False
        claim = materials._claim_manual_save

        def finish_overlapping_edit(session, *args):
            nonlocal changed_authority
            changed_authority = True
            with get_session_factory().session() as writer:
                if change == "target":
                    runtime_config.set_spoolman_config(
                        writer, base_url="http://replacement.invalid"
                    )
                else:
                    writer.get_one(User, operator_id).auth_version += 1
                    writer.commit()
            return claim(session, *args)

        monkeypatch.setattr(materials, "_claim_manual_save", finish_overlapping_edit)
        with get_session_factory().session() as losing_writer:
            actor = losing_writer.get_one(User, operator_id)
            with pytest.raises(OperationError, match=code):
                materials.replace_manual_state(
                    losing_writer, printer_id, payload, actor
                )
            assert not losing_writer.in_transaction()

        assert changed_authority
        with get_session_factory().session() as reader:
            current = materials.read_material_state(reader, printer_id)
        assert current.updated_at == expected
        assert current.slots == []

    def test_records_the_state_as_operator_declared(
        self, db_session: Session, printer: Printer, operator: User
    ) -> None:
        state = materials.replace_manual_state(
            db_session,
            int(printer.id),
            ManualMaterialStateUpdate(
                tools=[
                    MaterialToolWrite(
                        tool_key="tool0", label="Tool 0", nozzle_diameter_mm=0.4
                    )
                ],
                slots=[
                    MaterialSlotWrite(
                        slot_key="slot0",
                        label="Main spool",
                        tool_key="tool0",
                        state="loaded",
                        material_type="ABS",
                        color_hex="#000000",
                    )
                ],
            ),
            operator,
        )

        # The source is what decides whether a provider reading may shadow this
        # answer later, so it is part of the write rather than a display field.
        assert state.slots[0].source == MaterialSource.MANUAL
        assert state.slots[0].presence_basis == "declared"

    def test_refuses_two_slots_with_the_same_key(
        self, db_session: Session, printer: Printer, operator: User
    ) -> None:
        payload = ManualMaterialStateUpdate(
            tools=[MaterialToolWrite(tool_key="tool0", label="One")],
            slots=[
                MaterialSlotWrite(slot_key="same", label="One"),
                MaterialSlotWrite(slot_key="same", label="Two"),
            ],
        )

        with pytest.raises(
            materials.MaterialStateError, match="material_slot_duplicate"
        ):
            materials.replace_manual_state(
                db_session, int(printer.id), payload, operator
            )

    def test_refuses_a_slot_pointing_at_a_tool_that_is_not_declared(
        self, db_session: Session, printer: Printer, operator: User
    ) -> None:
        payload = ManualMaterialStateUpdate(
            slots=[MaterialSlotWrite(slot_key="feed", label="Feed", tool_key="missing")]
        )

        # A slot on no extruder cannot be routed off, so it is a state the
        # feature has no meaning for.
        with pytest.raises(
            materials.MaterialStateError, match="material_slot_tool_unknown"
        ):
            materials.replace_manual_state(
                db_session, int(printer.id), payload, operator
            )

    def test_refuses_a_loaded_slot_that_does_not_say_what_is_loaded(
        self, db_session: Session, printer: Printer, operator: User
    ) -> None:
        payload = ManualMaterialStateUpdate(
            slots=[MaterialSlotWrite(slot_key="feed", label="Feed", state="loaded")]
        )

        # "Something is in here" without "what" is the one input that could read
        # as a proven match to a check that only asks whether the slot is loaded.
        with pytest.raises(
            materials.MaterialStateError, match="loaded_material_type_required"
        ):
            materials.replace_manual_state(
                db_session, int(printer.id), payload, operator
            )

    def test_refuses_a_write_based_on_a_stale_read(
        self, db_session: Session, printer: Printer, operator: User
    ) -> None:
        stale_version = printer.updated_at
        load_manual_state(db_session, printer, operator)

        with pytest.raises(
            materials.MaterialStateError, match="material_state_changed"
        ):
            materials.replace_manual_state(
                db_session,
                int(printer.id),
                ManualMaterialStateUpdate(expected_updated_at=stale_version),
                operator,
            )

    def test_reports_a_printer_that_does_not_exist(
        self, db_session: Session, operator: User
    ) -> None:
        with pytest.raises(materials.MaterialStateError, match="printer_not_found"):
            materials.replace_manual_state(
                db_session, 999_999, ManualMaterialStateUpdate(), operator
            )


class TestMergeManualState:
    def test_persists_manual_fallbacks_hidden_by_provider(
        self, db_session: Session, printer: Printer, operator: User
    ) -> None:
        printer_id = int(printer.id)
        manual_tool = build_printer_tool(
            db_session, printer, label="Left nozzle", nozzle_diameter_mm=0.6
        )
        manual_slot = build_material_slot(
            db_session, printer, tool_key="tool0", material_type="ABS"
        )
        tool_id, slot_id = manual_tool.id, manual_slot.id
        observed_at = manual_slot.observed_at
        build_printer_tool(
            db_session, printer, source=MaterialSource.BAMBU_AMS, nozzle_diameter_mm=0.4
        )
        build_material_slot(db_session, printer, source=MaterialSource.BAMBU_AMS)
        initial = materials.read_material_state(db_session, printer_id)
        assert [row.source for row in initial.tools] == [MaterialSource.BAMBU_AMS]
        assert [row.source for row in initial.slots] == [MaterialSource.BAMBU_AMS]

        materials.replace_manual_state(
            db_session,
            printer_id,
            ManualMaterialStateUpdate.model_validate(
                {
                    "mode": "merge",
                    "expected_updated_at": initial.updated_at,
                    "tools": [{"tool_key": "tool0", "nozzle_diameter_mm": 0.8}],
                    "slots": [
                        MaterialSlotWrite(slot_key="new", label="New", tool_key="tool0")
                    ],
                }
            ),
            operator,
        )

        persisted_tool = db_session.get_one(PrinterTool, tool_id)
        persisted_slot = db_session.get_one(PrinterMaterialSlot, slot_id)
        assert (persisted_tool.label, persisted_tool.nozzle_diameter_mm) == (
            "Left nozzle",
            0.8,
        )
        assert persisted_slot.material_type == "ABS"
        assert persisted_slot.observed_at == observed_at

    def test_removes_only_the_named_manual_slot(
        self, db_session: Session, printer: Printer, operator: User
    ) -> None:
        printer_id = int(printer.id)
        removed = build_material_slot(db_session, printer)
        kept = build_material_slot(db_session, printer, slot_key="kept")
        provider = build_material_slot(
            db_session, printer, source=MaterialSource.BAMBU_AMS
        )
        removed_id, kept_id, provider_id = removed.id, kept.id, provider.id
        initial = materials.read_material_state(db_session, printer_id)

        materials.replace_manual_state(
            db_session,
            printer_id,
            ManualMaterialStateUpdate(
                mode="merge",
                expected_updated_at=initial.updated_at,
                removed_slot_keys=["slot0"],
            ),
            operator,
        )

        assert db_session.get(PrinterMaterialSlot, removed_id) is None
        assert db_session.get_one(PrinterMaterialSlot, kept_id).slot_key == "kept"
        assert db_session.get_one(PrinterMaterialSlot, provider_id).slot_key == "slot0"

    @pytest.mark.parametrize("tool_key", ["tool0", None], ids=["default", "unmapped"])
    def test_persists_only_the_manual_tool_the_feed_requires(
        self, db_session: Session, printer: Printer, operator: User, tool_key
    ) -> None:
        printer_id = int(printer.id)
        build_printer_tool(
            db_session, printer, source=MaterialSource.BAMBU_AMS, nozzle_diameter_mm=0.6
        )
        initial = materials.read_material_state(db_session, printer_id)

        materials.replace_manual_state(
            db_session,
            printer_id,
            ManualMaterialStateUpdate(
                mode="merge",
                expected_updated_at=initial.updated_at,
                slots=[
                    MaterialSlotWrite(slot_key="feed", label="Feed", tool_key=tool_key)
                ],
            ),
            operator,
        )

        persisted = materials.read_material_state(db_session, printer_id)
        assert persisted.slots[0].tool_key == tool_key
        manual_tools = db_session.exec(
            select(PrinterTool).where(
                PrinterTool.printer_id == printer_id,
                PrinterTool.source == MaterialSource.MANUAL,
            )
        ).all()
        assert [
            (row.tool_key, row.label, row.nozzle_diameter_mm) for row in manual_tools
        ] == ([("tool0", "Tool 0", None)] if tool_key == "tool0" else [])

    @pytest.mark.parametrize("limit", ["slots", "tools"])
    def test_refuses_resulting_limit_including_hidden_manual_rows(
        self, db_session: Session, printer: Printer, operator: User, limit
    ) -> None:
        printer_id = int(printer.id)
        tools = [
            MaterialToolWrite(tool_key=f"tool{i}", label="Tool") for i in range(16)
        ]
        slots = [
            MaterialSlotWrite(slot_key=f"slot{i}", label="Slot") for i in range(64)
        ]
        materials.replace_manual_state(
            db_session,
            printer_id,
            ManualMaterialStateUpdate(tools=tools, slots=slots),
            operator,
        )
        build_printer_tool(db_session, printer, source=MaterialSource.BAMBU_AMS)
        build_material_slot(db_session, printer, source=MaterialSource.BAMBU_AMS)
        original = materials.read_material_state(db_session, printer_id)
        extra = (
            {"slots": [MaterialSlotWrite(slot_key="overflow", label="Slot")]}
            if limit == "slots"
            else {"tools": [MaterialToolWrite(tool_key="overflow", label="Tool")]}
        )

        with pytest.raises(
            materials.MaterialStateError, match="material_state_limit_exceeded"
        ):
            materials.replace_manual_state(
                db_session,
                printer_id,
                ManualMaterialStateUpdate.model_validate(
                    {
                        "mode": "merge",
                        "expected_updated_at": original.updated_at,
                        **extra,
                    }
                ),
                operator,
            )

        db_session.commit()
        assert materials.read_material_state(db_session, printer_id) == original

    @pytest.mark.usefixtures("threaded_hub_db")
    def test_receipt_keeps_its_own_version_after_another_save(
        self, printer: Printer, operator: User
    ) -> None:
        printer_id, operator_id = int(printer.id), int(operator.id)
        sessions = get_session_factory()
        first_feed = MaterialSlotWrite(
            slot_key="feed",
            label="Feed",
            tool_key="tool0",
            state="loaded",
            material_type="PLA",
        )
        next_feed = first_feed.model_copy(update={"material_type": "PETG"})

        def save_following_edit(_session: Session) -> None:
            with sessions.session() as following:
                current = materials.read_material_state(following, printer_id)
                materials.replace_manual_state(
                    following,
                    printer_id,
                    ManualMaterialStateUpdate(
                        mode="merge",
                        expected_updated_at=current.updated_at,
                        slots=[next_feed],
                    ),
                    following.get_one(User, operator_id),
                )

        with sessions.session() as writer:
            actor = writer.get_one(User, operator_id)
            original = materials.read_material_state(writer, printer_id)
            event.listen(writer, "after_commit", save_following_edit, once=True)
            receipt = materials.replace_manual_state(
                writer,
                printer_id,
                ManualMaterialStateUpdate(
                    mode="merge",
                    expected_updated_at=original.updated_at,
                    slots=[first_feed],
                ),
                actor,
            )
            with sessions.session() as reader:
                latest = materials.read_material_state(reader, printer_id)

            assert [slot.material_type for slot in latest.slots] == ["PETG"]
            assert [slot.material_type for slot in receipt.slots] == ["PLA"]
            assert original.updated_at != receipt.updated_at != latest.updated_at
            with pytest.raises(
                materials.MaterialStateError, match="material_state_changed"
            ):
                materials.replace_manual_state(
                    writer,
                    printer_id,
                    ManualMaterialStateUpdate(
                        mode="merge",
                        expected_updated_at=receipt.updated_at,
                        slots=[first_feed],
                    ),
                    actor,
                )

        with sessions.session() as reader:
            assert materials.read_material_state(reader, printer_id) == latest
