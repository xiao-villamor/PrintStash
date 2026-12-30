"""Picking the machine a queued job should go to.

The routing preference is the whole material-aware feature expressed as an
ordering: a printer proven to have the right filament wins, a printer whose state
is *unproven* is next, and a printer proven to have the wrong filament is not
picked at all. That middle tier is what makes the feature shippable — most real
printers cannot report their spool, and a router that treated unproven as
unusable would refuse to print on almost anything.

Preferring a proven match over an unproven one is not just optimisation: it means
adding material state to one printer makes routing better rather than changing
nothing, so an operator who does the work sees a result.

Blocking is reported as a reason rather than an exception because the job stays
queued and the reason is shown against it — an operator can load the right
filament, or override with `ALLOW_MISMATCH` and accept the risk. Drain mode is
folded into the same decision, so a machine somebody is standing at drops out of
routing without being deleted.
"""

from __future__ import annotations

import pytest
from sqlmodel import Session

from app.db.models import (
    CompatibilityPolicy,
    FeedHoldReason,
    File,
    FileType,
    MaterialSource,
    Printer,
    PrinterProvider,
    PrinterStatus,
    RoutingStrategy,
    User,
)
from app.modules.printing import fleet, materials, printer_fit
from app.schemas.materials import (
    ManualMaterialStateUpdate,
    MaterialSlotWrite,
    MaterialToolWrite,
)
from tests.factories import (
    build_file,
    build_material_requirement,
    build_material_slot,
    build_model,
    build_print_job,
    build_printer,
    build_printer_tool,
    printer_config,
)
from tests.factories.printable import build_free_printer, build_printable
from tests.factories.stock_reservations import build_sliced_demand
from tests.integration.modules.printing.fleet.conftest import (
    drain,
    load_manual_state,
    requiring,
    snapshot_for,
    with_cfs,
)


@pytest.fixture
def fleet_of_three(
    db_session: Session, operator: User, pla_artifact: File
) -> dict[str, Printer]:
    """One printer proven right, one unproven, one proven wrong.

    All three tiers in one fixture because the ordering is only meaningful
    between them: a test with two of the three cannot tell "prefers compatible"
    from "avoids mismatch".
    """
    printers = {
        name: build_printer(
            db_session,
            name=name,
            moonraker_url=f"http://{name.lower()}",
            status=PrinterStatus.READY,
        )
        for name in ("PLA", "Unknown", "ABS")
    }
    load_manual_state(db_session, printers["PLA"], operator, material="PLA")
    load_manual_state(db_session, printers["ABS"], operator, material="ABS")
    return printers


class TestChoosePrinter:
    def test_automatic_routing_selects_the_format_compatible_printer(
        self, db_session: Session, pla_artifact: File
    ) -> None:
        pla_artifact.original_filename = "plate.bgcode"
        db_session.add(pla_artifact)
        text_only = build_printer(
            db_session,
            name="Text only",
            moonraker_url="http://text-only",
            status=PrinterStatus.READY,
        )
        prusa = build_printer(
            db_session,
            name="Core One",
            provider=PrinterProvider.PRUSALINK,
            prusalink_url="http://core-one",
            prusalink_auth_mode="api_key",
            prusalink_api_key="test-key",
            status=PrinterStatus.READY,
        )

        selected, blocked = fleet.choose_printer(
            db_session,
            RoutingStrategy.LEAST_BUSY,
            None,
            snapshot=snapshot_for(db_session, pla_artifact),
            file_id=int(pla_artifact.id),
        )

        assert selected is not None and selected.id == prusa.id
        assert selected.id != text_only.id
        assert blocked is None

    def test_manual_incompatible_printer_is_rejected(
        self, db_session: Session, pla_artifact: File
    ) -> None:
        pla_artifact.original_filename = "plate.bgcode"
        db_session.add(pla_artifact)
        text_only = build_printer(
            db_session,
            name="Manual text only",
            moonraker_url="http://manual-text-only",
            status=PrinterStatus.READY,
        )

        with pytest.raises(fleet.FleetError, match="artifact_format_not_supported"):
            fleet.choose_printer(
                db_session,
                RoutingStrategy.MANUAL,
                int(text_only.id),
                snapshot=snapshot_for(db_session, pla_artifact),
                file_id=int(pla_artifact.id),
            )

    def test_prefers_a_printer_proven_to_have_the_right_filament(
        self,
        db_session: Session,
        pla_artifact: File,
        fleet_of_three: dict[str, Printer],
    ) -> None:
        selected, blocked = fleet.choose_printer(
            db_session,
            RoutingStrategy.LEAST_BUSY,
            None,
            snapshot=snapshot_for(db_session, pla_artifact),
            file_id=int(pla_artifact.id),
        )

        assert selected is not None and selected.id == fleet_of_three["PLA"].id
        assert blocked is None

    def test_falls_back_to_a_printer_whose_state_is_unproven(
        self,
        db_session: Session,
        pla_artifact: File,
        fleet_of_three: dict[str, Printer],
    ) -> None:
        drain(db_session, fleet_of_three["PLA"])

        selected, blocked = fleet.choose_printer(
            db_session,
            RoutingStrategy.LEAST_BUSY,
            None,
            snapshot=snapshot_for(db_session, pla_artifact),
            file_id=int(pla_artifact.id),
        )

        # Most real printers cannot report their spool. Skipping them would leave
        # the feature refusing to print on nearly the whole fleet.
        assert selected is not None and selected.id == fleet_of_three["Unknown"].id
        assert blocked is None

    def test_picks_nothing_when_only_a_proven_mismatch_is_left(
        self,
        db_session: Session,
        pla_artifact: File,
        fleet_of_three: dict[str, Printer],
    ) -> None:
        drain(db_session, fleet_of_three["PLA"])
        drain(db_session, fleet_of_three["Unknown"])

        selected, blocked = fleet.choose_printer(
            db_session,
            RoutingStrategy.LEAST_BUSY,
            None,
            snapshot=snapshot_for(db_session, pla_artifact),
            file_id=int(pla_artifact.id),
        )

        # The job stays queued with a reason rather than starting a print that
        # wastes a spool. An operator loads the right filament, or overrides.
        assert selected is None
        assert blocked == "no_material_compatible_printer"

    def test_picks_a_proven_mismatch_when_the_caller_allows_one(
        self,
        db_session: Session,
        pla_artifact: File,
        fleet_of_three: dict[str, Printer],
    ) -> None:
        drain(db_session, fleet_of_three["PLA"])
        drain(db_session, fleet_of_three["Unknown"])

        selected, blocked = fleet.choose_printer(
            db_session,
            RoutingStrategy.LEAST_BUSY,
            None,
            snapshot=snapshot_for(db_session, pla_artifact),
            file_id=int(pla_artifact.id),
            compatibility_policy=CompatibilityPolicy.ALLOW_MISMATCH,
        )

        # The operator has seen the warning and accepted it; the router must not
        # keep refusing on their behalf.
        assert selected is not None and selected.id == fleet_of_three["ABS"].id
        assert blocked is None

    def test_blocks_the_default_strategy_when_the_default_printer_cannot_print_it(
        self,
        db_session: Session,
        printer: Printer,
        operator: User,
        pla_artifact: File,
    ) -> None:
        load_manual_state(db_session, printer, operator, material="ABS")
        printer.is_default = True
        db_session.add(printer)
        db_session.commit()

        _selected, blocked = fleet.choose_printer(
            db_session,
            RoutingStrategy.DEFAULT,
            None,
            snapshot=snapshot_for(db_session, pla_artifact),
            file_id=int(pla_artifact.id),
        )

        # "Default" does not mean "regardless": a default printer loaded with the
        # wrong filament blocks like any other proven mismatch.
        assert blocked == "no_material_compatible_printer"

    def test_reports_a_manual_target_that_does_not_exist(
        self, db_session: Session, pla_artifact: File
    ) -> None:
        with pytest.raises(fleet.FleetError, match="printer_not_found"):
            fleet.choose_printer(
                db_session,
                RoutingStrategy.MANUAL,
                999_999,
                snapshot=snapshot_for(db_session, pla_artifact),
                file_id=int(pla_artifact.id),
            )

    def test_only_considers_printers_in_the_requested_group(
        self, db_session: Session, artifact: File
    ) -> None:
        build_printer(
            db_session,
            name="Room A",
            moonraker_url="http://room-a",
            status=PrinterStatus.READY,
            group="room-a",
        )
        elsewhere = build_printer(
            db_session,
            name="Room B",
            moonraker_url="http://room-b",
            status=PrinterStatus.READY,
            group="room-b",
        )

        selected, _blocked = fleet.choose_printer(
            db_session,
            RoutingStrategy.LEAST_BUSY,
            None,
            snapshot=snapshot_for(db_session, artifact),
            file_id=int(artifact.id),
            target_group="room-a",
        )

        # A group is a physical place. Routing a job out of the room the operator
        # named leaves a print waiting on a machine nobody is standing at.
        assert selected is not None and selected.id != elsewhere.id
        assert selected.group == "room-a"

    def test_picks_nothing_when_the_requested_group_is_empty(
        self, db_session: Session, artifact: File, printer: Printer
    ) -> None:
        selected, _blocked = fleet.choose_printer(
            db_session,
            RoutingStrategy.LEAST_BUSY,
            None,
            snapshot=snapshot_for(db_session, artifact),
            file_id=int(artifact.id),
            target_group="room-nobody-has",
        )

        # Falling back to the whole fleet would quietly ignore the constraint.
        assert selected is None


class TestCompatibilityRank:
    def test_ranks_an_unproven_printer_ahead_of_a_proven_mismatch(
        self,
        db_session: Session,
        printer: Printer,
        operator: User,
        pla_artifact: File,
    ) -> None:
        unproven = build_printer(
            db_session,
            name="Unproven",
            moonraker_url="http://unproven",
            status=PrinterStatus.READY,
        )
        load_manual_state(db_session, printer, operator, material="ABS")
        snapshot = snapshot_for(db_session, pla_artifact)

        # The rank is the ordering `choose_printer` sorts on, asserted directly
        # so a reordering shows up here rather than as one surprising selection.
        assert (
            printer_fit.compatibility_rank(unproven, int(pla_artifact.id), snapshot)
            == 1
        )
        assert (
            printer_fit.compatibility_rank(printer, int(pla_artifact.id), snapshot) == 2
        )

    def test_ranks_a_printer_with_no_id_as_unproven(
        self, db_session: Session, pla_artifact: File
    ) -> None:
        # Reached while a printer is still being created. Ranking it as a
        # mismatch would exclude a machine nobody has described yet.
        assert (
            printer_fit.compatibility_rank(
                printer_config("Unsaved"),
                int(pla_artifact.id),
                snapshot_for(db_session, pla_artifact),
            )
            == 1
        )

    def test_ranks_a_printer_that_declared_no_nozzle_as_unproven(
        self, db_session: Session, printer: Printer, operator: User, pla_artifact: File
    ) -> None:
        load_manual_state(db_session, printer, operator, material="PLA", nozzle=None)

        assert (
            printer_fit.compatibility_rank(
                printer, int(pla_artifact.id), snapshot_for(db_session, pla_artifact)
            )
            == 1
        )

    def test_ranks_the_wrong_nozzle_as_a_mismatch(
        self, db_session: Session, printer: Printer, operator: User, pla_artifact: File
    ) -> None:
        load_manual_state(db_session, printer, operator, material="PLA", nozzle=0.6)

        assert (
            printer_fit.compatibility_rank(
                printer, int(pla_artifact.id), snapshot_for(db_session, pla_artifact)
            )
            == 2
        )

    def _declare(
        self,
        db_session: Session,
        printer: Printer,
        operator: User,
        types: list[str],
        tool_keys: list[str] | None = None,
    ) -> None:
        keys = tool_keys or ["tool0"] * len(types)
        materials.replace_manual_state(
            db_session,
            int(printer.id),
            ManualMaterialStateUpdate(
                tools=[
                    MaterialToolWrite(tool_key=key, label=key, nozzle_diameter_mm=0.4)
                    for key in dict.fromkeys(keys)
                ],
                slots=[
                    MaterialSlotWrite(
                        slot_key=f"feed-{index}",
                        label=f"Feed {index}",
                        tool_key=key,
                        state="loaded",
                        material_type=material,
                    )
                    for index, (material, key) in enumerate(
                        zip(types, keys, strict=True)
                    )
                ],
            ),
            operator,
        )

    @pytest.mark.parametrize("material", ["PLA", "ABS"])
    def test_ranks_moonraker_reference_as_unproven(
        self, db_session: Session, printer: Printer, pla_artifact: File, material: str
    ) -> None:
        build_printer_tool(db_session, printer)
        build_material_slot(
            db_session,
            printer,
            source=MaterialSource.MOONRAKER_SPOOLMAN,
            material_type=material,
            spool_id=7,
        )

        assert (
            printer_fit.compatibility_rank(
                printer, int(pla_artifact.id), snapshot_for(db_session, pla_artifact)
            )
            == 1
        )

    @pytest.mark.parametrize(
        "source",
        [
            MaterialSource.QIDI_BOX,
            MaterialSource.CREALITY_CFS,
            MaterialSource.SNAPMAKER_U1,
            MaterialSource.HAPPY_HARE,
            MaterialSource.MOONRAKER_LANES,
            MaterialSource.FLASHFORGE_STATION,
            MaterialSource.ELEGOO_CANVAS,
        ],
    )
    @pytest.mark.parametrize("material", ["PLA", "ABS"])
    def test_ranks_station_material_as_unproven(
        self,
        db_session: Session,
        printer: Printer,
        pla_artifact: File,
        material: str,
        source: MaterialSource,
    ) -> None:
        build_printer_tool(db_session, printer)
        build_material_slot(
            db_session,
            printer,
            source=source,
            slot_key="station-slot",
            material_type=material,
        )

        assert (
            printer_fit.compatibility_rank(
                printer, int(pla_artifact.id), snapshot_for(db_session, pla_artifact)
            )
            == 1
        )

    def test_ranks_a_multi_material_job_on_a_shared_tool_as_compatible(
        self, db_session: Session, printer: Printer, operator: User
    ) -> None:
        artifact = requiring(db_session, material="PLA", nozzle=0.4)
        build_material_requirement(
            db_session, artifact, tool_index=1, material_type="PETG"
        )
        self._declare(db_session, printer, operator, ["PLA", "PETG"])

        # Every tray of an AMS reaches the same extruder, so the job needs a
        # tray per material rather than a tool-to-tray map. This ranked as
        # unproven for every multi-material file on every such printer.
        assert (
            printer_fit.compatibility_rank(
                printer, int(artifact.id), snapshot_for(db_session, artifact)
            )
            == 0
        )

    def test_ranks_more_requirements_for_a_material_than_feeds_as_a_mismatch(
        self, db_session: Session, printer: Printer, operator: User
    ) -> None:
        artifact = requiring(db_session, material="PLA", nozzle=0.4)
        build_material_requirement(
            db_session, artifact, tool_index=1, material_type="PLA"
        )
        self._declare(db_session, printer, operator, ["PLA", "PETG"])

        assert (
            printer_fit.compatibility_rank(
                printer, int(artifact.id), snapshot_for(db_session, artifact)
            )
            == 2
        )

    def test_ranks_a_tool_the_printer_does_not_report_as_unproven(
        self, db_session: Session, printer: Printer, operator: User
    ) -> None:
        artifact = requiring(db_session, material="PLA", nozzle=0.4)
        build_material_requirement(
            db_session, artifact, tool_index=2, material_type="PETG"
        )
        self._declare(
            db_session, printer, operator, ["PLA", "PETG"], ["tool0", "tool1"]
        )

        assert (
            printer_fit.compatibility_rank(
                printer, int(artifact.id), snapshot_for(db_session, artifact)
            )
            == 1
        )


class TestAmsFeedHolds:
    @pytest.mark.parametrize(
        ("trays", "weights", "synced", "expected"),
        [
            pytest.param(["0:0", "0:1"], {0: 5.0}, True, None, id="one-filament"),
            pytest.param(
                ["0:0", "0:1"],
                {0: 5.0, 1: 5.0},
                True,
                FeedHoldReason.REQUIRED,
                id="several-filaments",
            ),
            pytest.param(
                ["0:0", "0:1", "128:0"],
                {0: 5.0, 1: 5.0},
                True,
                FeedHoldReason.REQUIRED,
                id="several-filaments-beside-an-ams-ht",
            ),
            pytest.param(
                ["128:0", "129:0"], {0: 5.0}, True, None, id="one-filament-only-ams-ht"
            ),
            pytest.param(
                ["128:0", "129:0"],
                {0: 5.0, 1: 5.0},
                True,
                FeedHoldReason.UNSUPPORTED,
                id="several-filaments-only-ams-ht",
            ),
            pytest.param(
                ["0:0", "0:1"],
                {},
                True,
                FeedHoldReason.STATE_UNKNOWN,
                id="unread-plate",
            ),
            pytest.param(
                ["0:0", "0:1"], {0: 5.0, 1: 5.0}, False, None, id="ams-not-synced"
            ),
        ],
    )
    def test_asks_for_the_trays_a_plate_cannot_guess(
        self,
        db_session: Session,
        trays: list[str],
        weights: dict[int, float | None],
        synced: bool,
        expected: FeedHoldReason | None,
    ) -> None:
        printer = build_printer(
            db_session,
            provider=PrinterProvider.BAMBU_LAN,
            status=PrinterStatus.READY,
            provider_material_sync_enabled=synced,
        )
        for tray in trays:
            build_material_slot(
                db_session,
                printer,
                slot_key=f"ams:{tray}",
                source=MaterialSource.BAMBU_AMS,
            )
        file = build_file(
            db_session,
            build_model(db_session),
            file_type=FileType.GCODE,
            filename="plates.gcode.3mf",
        )
        build_sliced_demand(db_session, file, 1, weights)

        chosen, reason = fleet.choose_printer(
            db_session,
            RoutingStrategy.LEAST_BUSY,
            None,
            snapshot=snapshot_for(db_session, file),
            file_id=file.id,
            plate_index=1,
            check_feeds=True,
        )

        assert (chosen.id if chosen else None, reason) == (printer.id, expected)


def ask(
    session: Session,
    file: File,
    strategy: RoutingStrategy = RoutingStrategy.LEAST_BUSY,
    printer: Printer | None = None,
    **options,
) -> tuple[str | None, str | None]:
    """The printer the queue picks, by name, with the reason it gives."""
    chosen, reason = fleet.choose_printer(
        session,
        strategy,
        printer.id if printer is not None else None,
        snapshot=snapshot_for(session, file),
        file_id=file.id,
        **options,
    )
    return (chosen.name if chosen is not None else None, reason)


class TestSlicedForAnotherMachine:
    """A G-code follows the travel and the start code of one machine."""

    @pytest.fixture
    def file(self, db_session: Session) -> File:
        return build_printable(db_session, build_model(db_session), machine="Voron 2.4")

    @pytest.fixture
    def mk4(self, db_session: Session) -> Printer:
        return build_free_printer(db_session, "Prusa", group="room", is_default=True)

    @pytest.fixture
    def voron(self, db_session: Session) -> Printer:
        return build_free_printer(
            db_session, "Voron", machine="Voron 2.4", group="room"
        )

    @pytest.mark.parametrize(
        "routing",
        [
            pytest.param({"strategy": RoutingStrategy.LEAST_BUSY}, id="least-busy"),
            pytest.param(
                {"strategy": RoutingStrategy.LEAST_BUSY, "target_group": "room"},
                id="group",
            ),
            pytest.param(
                {
                    "strategy": RoutingStrategy.LEAST_BUSY,
                    "compatibility_policy": CompatibilityPolicy.ALLOW_MISMATCH,
                },
                id="mismatch-allowed",
            ),
        ],
    )
    def test_least_busy_skips_the_printer_the_file_was_not_sliced_for(
        self, db_session: Session, file: File, mk4: Printer, voron: Printer, routing
    ) -> None:
        for _ in range(2):
            build_print_job(db_session, file, printer=voron)

        assert ask(db_session, file, **routing) == ("Voron", None)

    def test_least_busy_waits_for_the_busy_printer_of_that_machine(
        self, db_session: Session, file: File, mk4: Printer, voron: Printer
    ) -> None:
        voron.status = PrinterStatus.PRINTING
        db_session.commit()

        assert ask(db_session, file) == (None, "no_machine_compatible_printer")

    def test_a_group_without_that_machine_takes_nothing(
        self, db_session: Session, file: File, mk4: Printer, voron: Printer
    ) -> None:
        voron.group = "elsewhere"
        db_session.commit()

        assert ask(db_session, file, target_group="room") == (
            None,
            "no_machine_compatible_printer",
        )

    def test_a_fleet_without_a_free_printer_reports_that_first(
        self, db_session: Session, file: File, mk4: Printer, voron: Printer
    ) -> None:
        for printer in (mk4, voron):
            printer.status = PrinterStatus.PRINTING
        db_session.commit()

        assert ask(db_session, file) == (None, "no_eligible_printer")

    @pytest.mark.parametrize("policy", list(CompatibilityPolicy))
    def test_the_default_printer_of_another_machine_is_refused(
        self,
        db_session: Session,
        file: File,
        mk4: Printer,
        voron: Printer,
        policy: CompatibilityPolicy,
    ) -> None:
        assert ask(
            db_session, file, RoutingStrategy.DEFAULT, compatibility_policy=policy
        ) == (None, "no_machine_compatible_printer")

    def test_a_named_match_goes_before_a_printer_without_a_model(
        self, db_session: Session, file: File, voron: Printer
    ) -> None:
        build_free_printer(db_session, "Nameless", machine=None)
        build_print_job(db_session, file, printer=voron)

        assert ask(db_session, file) == ("Voron", None)

    @pytest.mark.parametrize(
        "facts",
        [
            pytest.param({"materials": ()}, id="no-material"),
            pytest.param({"materials": (), "nozzle_mm": None}, id="no-facts"),
        ],
    )
    def test_the_machine_counts_when_nothing_else_is_known(
        self, db_session: Session, mk4: Printer, voron: Printer, facts
    ) -> None:
        file = build_printable(
            db_session, build_model(db_session), machine="Voron 2.4", **facts
        )
        build_print_job(db_session, file, printer=voron)

        assert ask(db_session, file) == ("Voron", None)

    @pytest.mark.parametrize(
        "name",
        [
            pytest.param("Ender-3", id="nobody-goes-by-it"),
            pytest.param(None, id="not-recorded"),
            pytest.param("  ", id="blank"),
        ],
    )
    def test_a_name_no_printer_goes_by_excludes_none(
        self, db_session: Session, mk4: Printer, voron: Printer, name: str | None
    ) -> None:
        file = build_printable(db_session, build_model(db_session), machine=name)
        build_print_job(db_session, file, printer=voron)

        assert ask(db_session, file) == ("Prusa", None)

    def test_a_trashed_printer_lends_its_name_to_nobody(
        self, db_session: Session, file: File, mk4: Printer
    ) -> None:
        build_printer(db_session, model_name="Voron 2.4", trashed=True)

        assert ask(db_session, file) == ("Prusa", None)

    @pytest.mark.parametrize(
        ("policy", "confirm", "expected"),
        [
            pytest.param(
                CompatibilityPolicy.SAFE,
                True,
                "material_mismatch_confirmation_required",
                id="safe",
            ),
            pytest.param(
                CompatibilityPolicy.ALLOW_MISMATCH,
                False,
                "material_mismatch_confirmation_required",
                id="allowed-without-asking",
            ),
            pytest.param(
                CompatibilityPolicy.ALLOW_MISMATCH, True, None, id="confirmed"
            ),
        ],
    )
    def test_a_chosen_printer_of_another_machine_needs_confirmation(
        self,
        db_session: Session,
        file: File,
        mk4: Printer,
        voron: Printer,
        policy: CompatibilityPolicy,
        confirm: bool,
        expected: str | None,
    ) -> None:
        evidence = materials.compatibility_for_printer(
            db_session, int(file.id), int(mk4.id)
        ).compatibility_confirmation

        answer = ask(
            db_session,
            file,
            RoutingStrategy.MANUAL,
            mk4,
            compatibility_policy=policy,
            confirmation=evidence if confirm else None,
        )

        assert evidence is not None
        assert answer == ("Prusa", expected)

    def test_a_confirmation_is_for_one_printer(
        self, db_session: Session, file: File, mk4: Printer, voron: Printer
    ) -> None:
        other = build_free_printer(db_session, "Second Prusa")
        evidence = materials.compatibility_for_printer(
            db_session, int(file.id), int(mk4.id)
        ).compatibility_confirmation

        assert ask(
            db_session,
            file,
            RoutingStrategy.MANUAL,
            other,
            compatibility_policy=CompatibilityPolicy.ALLOW_MISMATCH,
            confirmation=evidence,
        ) == ("Second Prusa", "material_mismatch_confirmation_required")


class TestStationWithoutSlotChoice:
    """A CFS prints one filament. For several, PrintStash cannot name its slots."""

    @pytest.fixture
    def cfs(self, db_session: Session) -> Printer:
        return with_cfs(db_session, build_printer(db_session, "K2"))

    @pytest.mark.parametrize("strategy", ["manual", "least_busy"])
    @pytest.mark.parametrize(
        ("filaments", "expected"),
        [
            pytest.param(("PLA",), None, id="one"),
            pytest.param(("PLA", "PETG"), FeedHoldReason.UNSUPPORTED, id="several"),
            pytest.param((), FeedHoldReason.STATE_UNKNOWN, id="not-recorded"),
        ],
    )
    def test_holds_what_it_cannot_feed(
        self,
        db_session: Session,
        cfs: Printer,
        strategy: str,
        filaments: tuple[str, ...],
        expected: FeedHoldReason | None,
    ) -> None:
        file = build_printable(
            db_session, build_model(db_session), machine=None, materials=filaments
        )

        assert ask(
            db_session, file, RoutingStrategy(strategy), cfs, check_feeds=True
        ) == ("K2", expected)

    @pytest.mark.parametrize("busy", [False, True])
    def test_another_printer_takes_the_file(
        self, db_session: Session, cfs: Printer, busy: bool
    ) -> None:
        file = build_printable(
            db_session, build_model(db_session), machine=None, materials=("PLA", "PETG")
        )
        other = build_free_printer(db_session, "Two feeds", materials=("PLA", "PETG"))
        if busy:
            other.status = PrinterStatus.PRINTING
            db_session.commit()

        assert ask(db_session, file, check_feeds=True) == (
            (None, "no_eligible_printer") if busy else ("Two feeds", None)
        )

    @pytest.mark.parametrize(
        ("printer", "slot"),
        [
            pytest.param(
                {"provider_material_sync_enabled": False}, {}, id="sync-turned-off"
            ),
            pytest.param({}, {"observed_at": None}, id="never-observed"),
        ],
    )
    def test_slots_that_are_not_current_exclude_nothing(
        self, db_session: Session, printer, slot
    ) -> None:
        with_cfs(db_session, build_printer(db_session, "K2", **printer), **slot)
        file = build_printable(
            db_session, build_model(db_session), machine=None, materials=("PLA", "PETG")
        )

        assert ask(db_session, file, check_feeds=True) == ("K2", None)
