"""GET /api/v1/models/browse/printable: what a free printer can start now.

The promise is that "ready" means ready. A Model reaches that group only when
every fact a start needs is recorded and fits; a missing fact moves it to
"check first" with its reason, and a known conflict removes it. Offering a
print that then runs out of filament, or hiding one because a name was spelled
differently, are the two ways this read can be wrong.

It also crosses two access rules at once: a Model needs the edit role on its
collection to be printed, and a printer needs the print role. A person must not
learn of either through this list.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session

from app.core.time import utcnow
from app.db.models import (
    CollectionRole,
    File,
    FileRevisionStatus,
    MaterialSource,
    OperatorGateState,
    Printer,
    PrinterProvider,
    PrinterRole,
    PrinterStatus,
    PrintJobState,
    StartMode,
)
from app.modules.library.model_views import printable
from app.modules.printing import (
    print_spools,
    spool_levels,
    spoolman,
    spoolman_editing,
)
from tests.factories import (
    build_collection,
    build_design_version,
    build_material_slot,
    build_model,
    build_print_job,
    build_printer,
    build_printer_maintenance_window,
    build_printer_tool,
    build_system_config,
    grant_collection_role,
    grant_printer_role,
)
from tests.factories.library_scale import (
    SlicedFor,
    build_library_at_scale,
    slice_library_at_scale,
)
from tests.factories.printable import (
    SlicedPlate,
    build_free_printer,
    build_printable,
    build_printable_plates,
)
from tests.factories.stock_reservations import build_plain_demand
from tests.fakes.sqlite_work import query_plans

URL = "/api/v1/models/browse/printable"


@pytest.fixture
def ask(client: TestClient, auth_headers: dict[str, str]):
    def read(headers: dict[str, str] | None = None, **params: Any) -> dict[str, Any]:
        response = client.get(URL, params=params, headers=headers or auth_headers)
        assert response.status_code == 200, response.text
        return response.json()

    return read


def names(page: dict[str, Any]) -> list[str]:
    return [item["model"]["name"] for item in page["items"]]


@pytest.fixture
def inventory(monkeypatch: pytest.MonkeyPatch, db_session: Session):
    """A connected Spoolman whose spool 1 holds 100 g of filament 10."""
    spool_levels.reset_cache()
    spools = [{"id": 1, "remaining_weight": 100.0, "filament": {"id": 10}}]

    async def list_spools(self: Any, *, include_archived: bool = False) -> list[dict]:
        return spools

    monkeypatch.setattr(spoolman.SpoolmanClient, "list_spools", list_spools)
    build_system_config(
        db_session, spoolman_enabled=True, spoolman_base_url="http://spoolman.test"
    )
    yield spools
    spool_levels.reset_cache()


def tracked_printer(session: Session, *, filament_id: int = 10):
    printer = build_free_printer(session, materials=())
    build_material_slot(session, printer, spool_id=1, spool_filament_id=filament_id)
    return printer


def queue_from_the_spool(session: Session, file: File, printer: Printer) -> None:
    target = spoolman_editing.inventory_target(*spoolman_editing.read(session))
    assert target is not None
    print_spools.stage_plan(
        session,
        build_print_job(session, file, printer=printer),
        print_spools.plan_from_legacy(1, "Black PLA", 10),
        selection_target=print_spools.VerifiedSpoolTarget(target),
    )
    session.commit()


class TestReadyModels:
    def test_offers_a_model_with_what_the_card_needs(self, ask, db_session: Session):
        printer = build_free_printer(db_session)
        file = build_printable(
            db_session,
            build_model(db_session, "Bracket"),
            recommended=True,
            revision_label="Strong",
        )

        [item] = ask()["items"]

        assert item["model"]["name"] == "Bracket"
        assert {
            key: item[key] for key in item.keys() - {"model", "filename", "sliced_for"}
        } == {
            "printer_id": printer.id,
            "printer_name": "Workhorse",
            "file_id": file.id,
            "revision_number": 1,
            "revision_label": "Strong",
            "choice": "recommended",
            "plate_index": None,
            "estimated_time_s": 3600,
            "filament_g": 20.0,
            "reasons": [],
        }

    @pytest.mark.parametrize(
        "difference",
        [
            pytest.param({"materials": ("PETG",)}, id="material"),
            pytest.param({"materials": ("PLA+",)}, id="material-variant"),
            pytest.param({"materials": ("PLA", "PLA")}, id="second-feed"),
            pytest.param({"nozzle_mm": 0.6}, id="nozzle"),
            pytest.param({"filename": "part.bgcode"}, id="format"),
            pytest.param({"status": FileRevisionStatus.FAILED}, id="failed"),
            pytest.param({"status": FileRevisionStatus.ARCHIVED}, id="archived"),
            pytest.param({"trashed": True}, id="trashed"),
        ],
    )
    @pytest.mark.parametrize("group", ["ready", "check"])
    def test_leaves_out_a_known_conflict(
        self, ask, db_session: Session, difference: dict[str, Any], group: str
    ):
        build_free_printer(db_session)
        build_printable(db_session, build_model(db_session), **difference)

        assert ask(group=group)["items"] == []

    @pytest.mark.parametrize(
        ("job", "loaded"),
        [
            pytest.param("pla", "PLA", id="case"),
            pytest.param(" PLA ", "PLA", id="spaces"),
            pytest.param("PLÁ", "plá", id="accented"),
        ],
    )
    def test_reads_material_spellings_as_the_queue_does(
        self, ask, db_session: Session, job: str, loaded: str
    ):
        build_free_printer(db_session, materials=(loaded,))
        build_printable(db_session, build_model(db_session, "Part"), materials=(job,))

        assert names(ask()) == ["Part"]

    def test_leaves_out_a_gcode_sliced_for_another_printer_here(
        self, ask, db_session: Session
    ):
        build_free_printer(db_session)
        build_printer(db_session, model_name="Voron 2.4", status=PrinterStatus.OFFLINE)
        build_printable(db_session, build_model(db_session), machine="Voron 2.4")

        assert ask()["items"] == []
        assert ask(group="check")["items"] == []

    @pytest.mark.parametrize(
        ("seconds", "expected"),
        [
            pytest.param(3600, ["Part"], id="at-the-limit"),
            pytest.param(3601, [], id="over"),
        ],
    )
    def test_keeps_prints_within_the_time(
        self, ask, db_session: Session, seconds: int, expected: list[str]
    ):
        build_free_printer(db_session)
        build_printable(db_session, build_model(db_session, "Part"), seconds=seconds)

        assert names(ask(ready_within_s=3600)) == expected

    @pytest.mark.parametrize(
        ("hours", "offered"), [(3, ["Bracket"]), (1, []), (-1, [])]
    )
    def test_keeps_prints_that_end_before_a_scheduled_one(
        self, ask, db_session: Session, hours: int, offered: list[str]
    ):
        printer = build_free_printer(db_session)
        file = build_printable(
            db_session, build_model(db_session, "Bracket"), seconds=7200
        )
        build_print_job(
            db_session,
            file,
            printer=printer,
            start_mode=StartMode.AT_TIME,
            scheduled_start_at=utcnow().replace(tzinfo=None) + timedelta(hours=hours),
        )

        assert names(ask()) == offered

    def test_only_the_active_design_version_counts(self, ask, db_session: Session):
        build_free_printer(db_session)
        model = build_model(db_session)
        build_printable(db_session, model)
        build_design_version(db_session, model, activate=True)

        assert ask()["items"] == []

    def test_a_trashed_model_is_left_out(self, ask, db_session: Session):
        build_free_printer(db_session)
        model = build_model(db_session)
        build_printable(db_session, model)
        model.deleted_at = utcnow()
        db_session.commit()

        assert ask()["items"] == []


class TestRevisionChoice:
    def test_prefers_the_recommended_revision(self, ask, db_session: Session):
        build_free_printer(db_session)
        model = build_model(db_session)
        recommended = build_printable(db_session, model, recommended=True)
        build_printable(db_session, model, status=FileRevisionStatus.KNOWN_GOOD)

        [item] = ask()["items"]

        assert (item["file_id"], item["choice"]) == (recommended.id, "recommended")

    def test_falls_back_to_a_known_good_revision(self, ask, db_session: Session):
        build_free_printer(db_session)
        model = build_model(db_session)
        build_printable(db_session, model, recommended=True, materials=("ABS",))
        tested = build_printable(
            db_session, model, status=FileRevisionStatus.KNOWN_GOOD
        )
        build_printable(db_session, model, status=FileRevisionStatus.NEEDS_TEST)

        [item] = ask()["items"]

        assert (item["file_id"], item["choice"]) == (tested.id, "known_good")
        assert item["revision_number"] == 2

    def test_says_when_only_an_untested_revision_fits(self, ask, db_session: Session):
        build_free_printer(db_session)
        build_printable(db_session, build_model(db_session))

        assert ask()["items"][0]["choice"] == "untested"

    def test_offers_a_ready_revision_before_an_unsure_recommended_one(
        self, ask, db_session: Session
    ):
        build_free_printer(db_session)
        model = build_model(db_session)
        build_printable(db_session, model, recommended=True, grams=None)
        ready = build_printable(db_session, model)

        assert [item["file_id"] for item in ask()["items"]] == [ready.id]
        assert ask(group="check")["items"] == []


class TestCheckFirst:
    @pytest.mark.parametrize(
        ("gcode", "reason"),
        [
            pytest.param({"materials": ()}, "material_unknown", id="material"),
            pytest.param({"machine": None}, "sliced_for_unknown", id="machine"),
            pytest.param({"machine": "Ender-3"}, "sliced_for_other", id="other"),
            pytest.param({"nozzle_mm": None}, "nozzle_unknown", id="nozzle"),
            pytest.param({"grams": None}, "weight_unknown", id="weight"),
        ],
    )
    def test_names_the_fact_missing_from_the_gcode(
        self, ask, db_session: Session, gcode: dict[str, Any], reason: str
    ):
        build_free_printer(db_session)
        build_printable(db_session, build_model(db_session), **gcode)

        found = ask()["items"] + ask(group="check")["items"]

        assert [item["reasons"] for item in found] == [[reason]]

    @pytest.mark.parametrize(
        ("printer", "reason"),
        [
            pytest.param({"materials": ()}, "feed_unknown", id="feeds"),
            pytest.param({"machine": None}, "printer_model_unknown", id="machine"),
            pytest.param({"nozzle_mm": None}, "printer_nozzle_unknown", id="nozzle"),
        ],
    )
    def test_names_the_fact_missing_from_the_printer(
        self, ask, db_session: Session, printer: dict[str, Any], reason: str
    ):
        build_free_printer(db_session, **printer)
        build_printable(db_session, build_model(db_session))

        assert ask()["items"] == []
        assert [item["reasons"] for item in ask(group="check")["items"]] == [[reason]]

    def test_a_missing_time_matters_only_with_a_limit(self, ask, db_session: Session):
        build_free_printer(db_session)
        build_printable(db_session, build_model(db_session), seconds=None)

        assert ask()["items"][0]["reasons"] == []
        [item] = ask(group="check", ready_within_s=3600)["items"]
        assert item["reasons"] == ["time_unknown"]

    def test_a_loaded_feed_of_unknown_material_is_never_a_mismatch(
        self, ask, db_session: Session
    ):
        printer = build_free_printer(db_session, materials=("PETG",))
        build_material_slot(db_session, printer, slot_key="feed9", material_type=None)
        build_printable(db_session, build_model(db_session))

        [item] = ask(group="check")["items"]

        assert item["reasons"] == ["feed_unknown"]

    def test_a_moonraker_spool_number_does_not_prove_a_feed(
        self, ask, db_session: Session
    ):
        printer = build_free_printer(db_session, materials=())
        build_material_slot(
            db_session, printer, source=MaterialSource.MOONRAKER_SPOOLMAN
        )
        build_printable(db_session, build_model(db_session))

        assert ask(group="check")["items"][0]["reasons"] == ["feed_unknown"]

    def test_never_repeats_a_ready_model(self, ask, db_session: Session):
        build_free_printer(db_session)
        build_printable(db_session, build_model(db_session, "Ready"))
        build_printable(db_session, build_model(db_session, "Unsure"), machine=None)

        assert names(ask()) == ["Ready"]
        assert names(ask(group="check")) == ["Unsure"]


class TestPlates:
    def test_names_the_plate_that_fits(self, ask, db_session: Session):
        build_free_printer(db_session)
        build_printable_plates(
            db_session,
            build_model(db_session),
            {1: SlicedPlate(material="PETG"), 2: SlicedPlate(seconds=900, grams=7.5)},
        )

        [item] = ask()["items"]

        assert (
            item["plate_index"],
            item["estimated_time_s"],
            item["filament_g"],
        ) == (2, 900, 7.5)

    def test_a_plate_over_the_time_does_not_hide_a_shorter_one(
        self, ask, db_session: Session
    ):
        build_free_printer(db_session)
        build_printable_plates(
            db_session,
            build_model(db_session),
            {1: SlicedPlate(seconds=9000), 2: SlicedPlate(seconds=600)},
        )

        assert ask(ready_within_s=3600)["items"][0]["plate_index"] == 2

    def test_leaves_out_an_archive_none_of_whose_plates_fit(
        self, ask, db_session: Session
    ):
        build_free_printer(db_session)
        build_printable_plates(
            db_session,
            build_model(db_session),
            {1: SlicedPlate(material="PETG"), 2: SlicedPlate(material="ASA")},
        )

        assert ask()["items"] == []
        assert ask(group="check")["items"] == []

    def test_an_archive_not_read_yet_must_be_checked(self, ask, db_session: Session):
        build_free_printer(db_session)
        build_printable_plates(db_session, build_model(db_session), {})

        assert "material_unknown" in ask(group="check")["items"][0]["reasons"]


class TestBambuFeeds:
    @pytest.mark.parametrize(
        ("serial", "expected"),
        [
            pytest.param("26A00A000000001", [], id="a2l-has-no-feed-assignment"),
            pytest.param("01P00A000000001", ["Two colors"], id="p1s-assigns-feeds"),
        ],
    )
    def test_offers_several_filaments_only_where_feeds_can_be_assigned(
        self, ask, db_session: Session, serial: str, expected: list[str]
    ):
        printer = build_free_printer(
            db_session,
            materials=(),
            provider=PrinterProvider.BAMBU_LAN,
            bambu_host="127.0.0.1",
            bambu_serial=serial,
            bambu_access_code="12345678",
        )
        for tray, material in enumerate(("PLA", "PETG")):
            build_material_slot(
                db_session, printer, slot_key=f"ams:0:{tray}", material_type=material
            )
        build_printable(
            db_session,
            build_model(db_session, "Two colors"),
            materials=("PLA", "PETG"),
            filename="two.gcode.3mf",
        )

        offered = names(ask()) + names(ask(group="check"))

        assert offered == expected


class TestStationWithoutSlotChoice:
    @pytest.mark.parametrize(
        ("materials", "expected"),
        [
            pytest.param(("PLA",), ["Part"], id="one"),
            pytest.param(("PLA", "PETG"), [], id="several"),
            pytest.param((), [], id="not-recorded"),
        ],
    )
    def test_a_cfs_is_offered_one_filament_only(
        self, ask, db_session: Session, materials, expected: list[str]
    ):
        printer = build_free_printer(db_session, materials=())
        for letter, material in (("A", "PLA"), ("B", "PETG")):
            build_material_slot(
                db_session,
                printer,
                slot_key=f"creality_cfs:1:{letter}",
                source=MaterialSource.CREALITY_CFS,
                material_type=material,
            )
        build_printable(
            db_session, build_model(db_session, "Part"), materials=materials
        )

        assert names(ask()) + names(ask(group="check")) == expected


class TestFilamentLeft:
    @pytest.mark.parametrize(
        ("grams", "expected"),
        [pytest.param(100, 1, id="exactly-enough"), pytest.param(100.5, 0, id="short")],
    )
    def test_compares_the_estimate_with_the_spool(
        self, ask, db_session: Session, inventory, grams: float, expected: int
    ):
        tracked_printer(db_session)
        build_printable(db_session, build_model(db_session), grams=grams)

        page = ask()

        assert len(page["items"]) == expected
        assert page["filament_amounts"] == "available"
        assert ask(group="check")["items"] == []

    def test_grams_reserved_by_the_queue_are_not_free(
        self, ask, db_session: Session, inventory
    ):
        printer = tracked_printer(db_session)
        queued = build_printable(db_session, build_model(db_session), grams=60)
        build_plain_demand(db_session, queued, 60)
        queue_from_the_spool(db_session, queued, printer)
        build_printable(db_session, build_model(db_session, "Fits"), grams=40)
        build_printable(db_session, build_model(db_session, "Short"), grams=41)

        assert {"Fits", "Short"}.intersection(names(ask())) == {"Fits"}

    def test_a_queued_print_of_unknown_weight_makes_the_spool_uncertain(
        self, ask, db_session: Session, inventory
    ):
        printer = tracked_printer(db_session)
        queued = build_printable(
            db_session, build_model(db_session), materials=("ABS",)
        )
        queue_from_the_spool(db_session, queued, printer)
        build_printable(db_session, build_model(db_session))

        [item] = ask()["items"]

        assert item["reasons"] == ["spool_uncertain"]

    def test_a_replaced_spool_number_sets_no_limit(
        self, ask, db_session: Session, inventory
    ):
        tracked_printer(db_session, filament_id=99)
        build_printable(db_session, build_model(db_session), grams=900)

        assert ask()["items"][0]["reasons"] == []

    def test_says_when_the_inventory_cannot_be_read(
        self, ask, db_session: Session, inventory, monkeypatch
    ):
        async def refuse(self: Any, *, include_archived: bool = False):
            raise spoolman.SpoolmanError(
                "unreachable", code=spoolman.SpoolmanFailure.UNREACHABLE
            )

        monkeypatch.setattr(spoolman.SpoolmanClient, "list_spools", refuse)
        tracked_printer(db_session)
        build_printable(db_session, build_model(db_session), grams=900)

        page = ask()

        assert page["filament_amounts"] == "unavailable"
        assert len(page["items"]) == 1

    def test_a_split_that_is_not_recorded_must_be_checked(
        self, ask, db_session: Session, inventory
    ):
        printer = tracked_printer(db_session)
        build_material_slot(db_session, printer, slot_key="s2", material_type="PETG")
        build_printable(
            db_session,
            build_model(db_session),
            materials=("PLA", "PETG"),
            grams=150,
        )

        assert ask()["items"][0]["reasons"] == ["weight_unknown"]


class TestPrinters:
    @pytest.mark.parametrize(
        "state",
        [
            pytest.param({"status": PrinterStatus.PRINTING}, id="printing"),
            pytest.param({"status": PrinterStatus.OFFLINE}, id="offline"),
            pytest.param({"status": PrinterStatus.UNKNOWN}, id="never-seen"),
            pytest.param({"drain_mode": True}, id="drain"),
        ],
    )
    def test_says_when_no_printer_is_free(
        self, ask, db_session: Session, state: dict[str, Any]
    ):
        build_free_printer(db_session, **state)
        build_printable(db_session, build_model(db_session))

        page = ask()

        assert (page["items"], page["nothing"]) == ([], "no_free_printer")

    def test_a_printer_in_maintenance_is_not_free(self, ask, db_session: Session):
        now = utcnow()
        build_printer_maintenance_window(
            db_session,
            build_free_printer(db_session),
            starts_at=now - timedelta(hours=1),
            ends_at=now + timedelta(hours=1),
        )

        assert ask()["nothing"] == "no_free_printer"

    def test_a_bed_waiting_for_release_is_not_free(self, ask, db_session: Session):
        printer = build_free_printer(db_session, operator_release_required=True)
        file = build_printable(db_session, build_model(db_session))
        build_print_job(
            db_session,
            file,
            printer=printer,
            state=PrintJobState.COMPLETED,
            operator_gate_state=OperatorGateState.PENDING,
        )

        assert ask()["nothing"] == "no_free_printer"

    def test_says_when_there_is_no_printer(self, ask, db_session: Session):
        build_printable(db_session, build_model(db_session))

        assert ask()["nothing"] == "no_printer"

    def test_says_when_the_loaded_filament_is_the_obstacle(
        self, ask, db_session: Session
    ):
        build_free_printer(db_session, materials=("TPU",))
        build_printable(db_session, build_model(db_session))

        assert ask()["nothing"] == "no_loaded_filament"

    def test_says_when_nothing_else_matches(self, ask, db_session: Session):
        build_free_printer(db_session)

        assert ask()["nothing"] == "no_match"

    def test_offers_the_default_printer_first(self, ask, db_session: Session):
        build_free_printer(db_session, "First")
        build_free_printer(db_session, "Default", is_default=True)
        build_printable(db_session, build_model(db_session))

        assert ask()["items"][0]["printer_name"] == "Default"

    def test_keeps_to_the_requested_printer(self, ask, db_session: Session):
        build_free_printer(db_session, "First")
        second = build_free_printer(db_session, "Second", materials=("PETG",))
        build_printable(db_session, build_model(db_session, "PLA part"))
        build_printable(
            db_session, build_model(db_session, "PETG part"), materials=("PETG",)
        )

        assert names(ask(ready_printer_id=second.id)) == ["PETG part"]

    def test_a_toolchanger_needs_the_material_on_the_right_tool(
        self, ask, db_session: Session
    ):
        printer = build_free_printer(db_session, materials=())
        build_printer_tool(db_session, printer, tool_key="tool1")
        build_material_slot(
            db_session, printer, slot_key="a", tool_key="tool0", material_type="PETG"
        )
        build_material_slot(
            db_session, printer, slot_key="b", tool_key="tool1", material_type="PLA"
        )
        build_printable(db_session, build_model(db_session, "Swapped"))
        build_printable(
            db_session, build_model(db_session, "Right"), materials=("PETG", "PLA")
        )

        assert names(ask()) == ["Right"]


class TestAccess:
    @pytest.fixture
    def member(self, make_user, headers_for, db_session: Session):
        """Someone who may print from one folder on one printer."""
        user = make_user()
        folder = build_collection(db_session, "Shared")
        grant_collection_role(db_session, user, folder, CollectionRole.EDIT)
        printer = build_free_printer(db_session, "Granted")
        grant_printer_role(db_session, user, printer, PrinterRole.PRINT)
        return user, headers_for(user, scope="read"), folder, printer

    def test_requires_an_account(self, client: TestClient):
        assert client.get(URL).status_code == 401

    def test_lists_only_models_the_person_may_print(
        self, ask, member, db_session: Session
    ):
        user, headers, folder, _ = member
        viewed = build_collection(db_session, "Viewed")
        grant_collection_role(db_session, user, viewed, CollectionRole.VIEW)
        build_printable(db_session, build_model(db_session, "Mine", collection=folder))
        build_printable(db_session, build_model(db_session, "Seen", collection=viewed))
        build_printable(db_session, build_model(db_session, "Hidden"))

        assert names(ask(headers)) == ["Mine"]

    def test_never_offers_a_printer_the_person_may_only_view(
        self, ask, member, db_session: Session
    ):
        user, headers, folder, _ = member
        viewed = build_free_printer(db_session, "Viewed", materials=("PETG",))
        grant_printer_role(db_session, user, viewed, PrinterRole.VIEW)
        build_free_printer(db_session, "Private", materials=("ASA",))
        build_printable(
            db_session, build_model(db_session, collection=folder), materials=("PETG",)
        )
        build_printable(
            db_session, build_model(db_session, collection=folder), materials=("ASA",)
        )

        assert ask(headers)["items"] == []

    def test_refuses_a_requested_printer_without_the_print_role(
        self, client: TestClient, member, db_session: Session
    ):
        user, headers, _, _ = member
        viewed = build_free_printer(db_session, "Viewed")
        grant_printer_role(db_session, user, viewed, PrinterRole.VIEW)

        response = client.get(
            URL, params={"ready_printer_id": viewed.id}, headers=headers
        )

        assert response.status_code == 403
        assert response.json()["detail"] == "printer_permission_denied"

    def test_a_person_without_any_printer_is_told_so(
        self, ask, make_user, headers_for, db_session: Session
    ):
        build_free_printer(db_session)

        assert ask(headers_for(make_user(), scope="read"))["nothing"] == "no_printer"

    def test_keeps_the_presence_filter_for_administrators(
        self, client: TestClient, member
    ):
        response = client.get(
            URL, params={"printer_presence": "any"}, headers=member[1]
        )

        assert response.status_code == 403


class TestPaging:
    @pytest.mark.parametrize(
        "sort",
        [
            "date-desc",
            "name-asc",
            "filament-asc",
            "duration-asc",
            "success-desc",
            "printed-desc",
            "cost-asc",
        ],
    )
    def test_every_order_continues_without_repeating(
        self, ask, db_session: Session, sort: str
    ):
        build_free_printer(db_session)
        expected = [f"Part {index}" for index in range(5)]
        for index, name in enumerate(expected):
            build_printable(db_session, build_model(db_session, name), grams=10 + index)

        first = ask(sort=sort, limit=2)
        second = ask(sort=sort, limit=2, cursor=first["next_cursor"])
        third = ask(sort=sort, limit=2, cursor=second["next_cursor"])

        seen = names(first) + names(second) + names(third)
        assert sorted(seen) == expected
        assert third["next_cursor"] is None

    def test_a_page_of_near_misses_hands_over_a_cursor(
        self, ask, db_session: Session, inventory, monkeypatch
    ):
        monkeypatch.setattr(printable, "SCAN_LIMIT", 3)
        tracked_printer(db_session)
        build_printable(db_session, build_model(db_session, "Fits"), grams=5)
        for _ in range(3):
            build_printable(db_session, build_model(db_session), grams=900)

        first = ask(sort="date-desc")
        second = ask(sort="date-desc", cursor=first["next_cursor"])

        assert (first["items"], first["nothing"]) == ([], None)
        assert names(second) == ["Fits"]

    def test_refuses_a_cursor_of_another_search(
        self, client: TestClient, auth_headers, ask, db_session: Session
    ):
        build_free_printer(db_session)
        for _ in range(2):
            build_printable(db_session, build_model(db_session))
        cursor = ask(limit=1)["next_cursor"]

        response = client.get(
            URL, params={"cursor": cursor, "ready_within_s": 7200}, headers=auth_headers
        )

        assert response.json()["detail"] == "browse_cursor_invalid"

    def test_narrows_with_the_other_library_filters(self, ask, db_session: Session):
        build_free_printer(db_session)
        folder = build_collection(db_session, "Tools")
        build_printable(db_session, build_model(db_session, "Clamp", collection=folder))
        build_printable(db_session, build_model(db_session, "Vase", collection=folder))
        build_printable(db_session, build_model(db_session, "Clamp stand"))

        assert names(ask(q="clamp", collection=folder.path)) == ["Clamp"]


class TestScale:
    def test_reads_files_by_index(self, ask, db_session: Session):
        build_free_printer(db_session)
        build_library_at_scale(db_session, collections=5, models=200)
        slice_library_at_scale(db_session, lambda index: SlicedFor())
        db_session.commit()

        with query_plans(db_session) as plans:
            page = ask(ready_within_s=7200, limit=10)

        assert len(page["items"]) == 10
        assert {"SCAN files", "SCAN models"}.isdisjoint(plans)

    def test_more_free_printers_run_no_more_statements(
        self, ask, db_session: Session, sql_statements
    ):
        counted = []
        for name in ("First", "Second", "Third"):
            build_free_printer(db_session, name)
            with sql_statements.recording():
                ask()
            counted.append(sql_statements.count)

        assert len(set(counted)) == 1, counted

    def test_runs_as_many_statements_at_ten_times_the_size(
        self, ask, db_session: Session, sql_statements
    ):
        build_free_printer(db_session)
        build_library_at_scale(db_session, collections=5, models=70)
        slice_library_at_scale(db_session, lambda index: SlicedFor())
        ask(limit=10)
        with sql_statements.recording():
            ask(limit=10)
        small = (sql_statements.count, sql_statements.max_bound_parameters)
        build_library_at_scale(db_session, collections=45, models=630)
        slice_library_at_scale(db_session, lambda index: SlicedFor())

        with sql_statements.recording():
            ask(limit=10)

        assert (sql_statements.count, sql_statements.max_bound_parameters) == small
