"""A Bambu printer measures no filament, so the slicer's weights are charged.

Spoolman has no way to tell two equal charges apart, so what matters most is
that a charge is never sent twice, and that nothing is charged unless PrintStash
sent the print to spools somebody chose from the current inventory.
"""

import asyncio
import io
import json
import zipfile
from datetime import timedelta

import httpx
import pytest
from sqlmodel import Session, select

from app.core.errors import OperationError
from app.core.time import utcnow
from app.db.models import (
    FileType,
    Job,
    JobKind,
    JobState,
    MaterialSlotState,
    MaterialSource,
    Printer,
    PrinterProvider,
    PrintJob,
    PrintJobFeedAssignment,
    PrintJobFeedChange,
    PrintJobState,
    SpoolConsumptionReceipt,
    SpoolReservationAttempt,
    StockAttemptState,
)
from app.db.models.spool_consumption import (
    SpoolConsumptionBasis,
    SpoolConsumptionResolution,
)
from app.db.models.spool_consumption import SpoolConsumptionReason as Reason
from app.db.models.spool_consumption import SpoolConsumptionState as State
from app.modules.administration import runtime_config
from app.modules.printing import (
    print_spools,
    printer_hub,
    production_attempts,
    spool_consumption_admin,
    spool_reservations,
    spoolman_editing,
)
from app.modules.storage.storage_backend.runtime import get_backend
from app.modules.work import service as work_service
from app.schemas.editing import EditPrecondition
from tests.factories import build_file, build_model, build_print_job, build_user
from tests.factories.printers import build_material_slot
from tests.factories.stock_reservations import build_sliced_demand

REMOTE = "plate.gcode.3mf"
PLATE = 1
WEIGHTS = {0: 30.0, 1: 10.0}
RED, BLUE = "#FF0000", "#0000FF"
TOOLPATH = (
    b"M83\nT0\n; CHANGE_LAYER\n; layer num/total_layer_count: 1/2\nG1 X1 E1\n"
    b"T1\nG1 X1 E2\n"
    b"; CHANGE_LAYER\n; layer num/total_layer_count: 2/2\nT0\nG1 X1 E2\n"
)
"""By the end of layer 1: a third of the first filament, all of the second."""


class Spoolman:
    """The inventory on the network: what it was charged, and how it answers."""

    def __init__(self) -> None:
        self.charged: list[tuple[int, float]] = []
        self.online = True
        self.loses_the_answer = False

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if not self.online:
            raise httpx.ConnectError("offline", request=request)
        spool_id = int(request.url.path.split("/spool/")[1].split("/")[0])
        if request.method == "PUT":
            grams = json.loads(request.content)["use_weight"]
            self.charged.append((spool_id, pytest.approx(grams)))
            if self.loses_the_answer:
                raise httpx.ReadTimeout("lost", request=request)
        return httpx.Response(200, json={"id": spool_id}, request=request)


@pytest.fixture
def inventory(db_session, monkeypatch) -> Spoolman:
    wire = Spoolman()

    async def answer(_transport, request: httpx.Request) -> httpx.Response:
        await request.aread()
        return wire(request)

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", answer)
    runtime_config.set_spoolman_config(db_session, base_url="http://spoolman.invalid")
    runtime_config.set_spoolman_enabled(db_session, True)
    runtime_config.set_spoolman_write_enabled(db_session, True)
    return wire


@pytest.fixture
def printer(make_printer) -> Printer:
    return make_printer("A1", provider=PrinterProvider.BAMBU_LAN)


def _project(toolpath: bytes) -> bytes:
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w") as archive:
        archive.writestr(f"Metadata/plate_{PLATE}.gcode", toolpath)
    return stream.getvalue()


@pytest.fixture
def sent(db_session, inventory, printer):
    """A print PrintStash sent, that the printer confirmed and is running."""

    def _sent(
        on: Printer = printer,
        *,
        spools: dict[int, int] | None = None,
        demands: dict[str, str | None] | None = None,
        toolpath: bytes = TOOLPATH,
        stored: bool = True,
        **job_fields: object,
    ) -> PrintJob:
        spools = spools or {0: 1, 1: 2}
        content = _project(toolpath)
        artifact = build_file(
            db_session,
            build_model(db_session),
            filename=REMOTE,
            file_type=FileType.GCODE,
            content=content,
        )
        if stored:
            get_backend().write_bytes(content, artifact.path)
        build_sliced_demand(db_session, artifact, PLATE, WEIGHTS)
        now = utcnow().replace(tzinfo=None)
        fields = {
            "start_requested_at": now - timedelta(hours=1),
            "start_confirmed_at": now - timedelta(hours=1),
            "external_total_layers": 2,
            **job_fields,
        }
        job = build_print_job(
            db_session,
            artifact,
            printer=on,
            state=PrintJobState.PRINTING,
            source="vault",
            plate_index=PLATE,
            remote_filename=REMOTE,
            dispatch_attempts=1,
            **fields,
        )
        edit, config = spoolman_editing.read(db_session)
        target = spoolman_editing.inventory_target(edit, config)
        assert target is not None
        print_spools.stage_plan(
            db_session,
            job,
            tuple(
                print_spools.PlannedSpool(
                    tool, print_spools.SpoolSnapshot(spool, None, None)
                )
                for tool, spool in spools.items()
            ),
            selection_target=print_spools.VerifiedSpoolTarget(target),
        )
        if demands is None:
            grams: dict[int, float] = {}
            for tool, spool in spools.items():
                grams[spool] = grams.get(spool, 0) + WEIGHTS[tool]
            demands = {str(spool): str(total) for spool, total in grams.items()}
        db_session.add(
            SpoolReservationAttempt(
                job_id=job.id,
                printer_id=on.id,
                plate_index=PLATE,
                selection_target=target,
                demands_g=demands,
                state=StockAttemptState.COMMAND_PENDING,
            )
        )
        production_attempts.record(db_session, job, observed=True)
        db_session.commit()
        return job

    return _sent


@pytest.fixture
def report(hub, printer, monkeypatch):
    """One report from the printer, as its connection delivers it."""
    monkeypatch.setattr(printer_hub, "_JOB_PROGRESS_WRITE_INTERVAL_S", 0)

    def _report(state: str, progress: float = 0.0, **stats: object) -> None:
        asyncio.run(hub._sync_active_job(printer.id, state, REMOTE, progress, stats))

    return _report


@pytest.fixture
def chosen_feeds(db_session):
    """The trays a person chose for a print, one for each filament."""

    def _chosen(job: PrintJob, slots: dict[int, str], color: str = RED) -> None:
        person = build_user(db_session, superuser=True)
        for filament, slot_key in slots.items():
            db_session.add(
                PrintJobFeedAssignment(
                    job_id=job.id,
                    filament_index=filament,
                    slot_key=slot_key,
                    expected_material="PLA",
                    expected_color=RED if filament == 0 else color,
                    assigned_by=person.id,
                )
            )
        db_session.commit()

    return _chosen


@pytest.fixture
def trays(db_session, printer):
    """What the AMS last said about its trays."""

    def _trays(**loaded: tuple[str, MaterialSlotState]) -> None:
        for name, (color, state) in loaded.items():
            build_material_slot(
                db_session,
                printer,
                slot_key=f"ams:0:{name[-1]}",
                source=MaterialSource.BAMBU_AMS,
                color_hex=color,
                state=state,
            )
        db_session.commit()

    return _trays


def _owed(session: Session) -> list[tuple[int | None, str | None, float | None]]:
    return [(row.spool_id, row.feed_key, row.grams) for row in _receipts(session)]


def _receipts(session: Session) -> list[SpoolConsumptionReceipt]:
    session.rollback()
    session.expire_all()
    return list(
        session.exec(
            select(SpoolConsumptionReceipt).order_by(SpoolConsumptionReceipt.spool_id)
        )
    )


def _stock(session: Session) -> SpoolReservationAttempt:
    session.rollback()
    session.expire_all()
    return session.exec(select(SpoolReservationAttempt)).one()


def _actor(session: Session) -> spool_reservations.StockActor:
    user = build_user(session, superuser=True)
    assert user.id is not None
    return spool_reservations.StockActor(user.id, user.auth_version)


class TestCompletedPrint:
    def test_charges_each_spool_its_planned_weight(
        self, db_session, inventory, sent, report, work_engine
    ) -> None:
        sent()

        report("complete", 1.0)
        work_engine.drain()

        assert inventory.charged == [(1, 30.0), (2, 10.0)]
        receipts = _receipts(db_session)
        assert [(row.state, row.basis) for row in receipts] == [
            (State.APPLIED, SpoolConsumptionBasis.ESTIMATED)
        ] * 2
        assert _stock(db_session).state is StockAttemptState.SETTLED

    def test_charges_a_shared_spool_once(
        self, inventory, sent, report, work_engine
    ) -> None:
        sent(spools={0: 1, 1: 1})

        report("complete", 1.0)
        work_engine.drain()

        assert inventory.charged == [(1, 40.0)]

    def test_records_the_debt_before_asking_spoolman(
        self, db_session, inventory, sent, report
    ) -> None:
        sent()

        report("complete", 1.0)

        assert [row.reason for row in _receipts(db_session)] == [
            Reason.INTERRUPTED_BEFORE_DISPATCH
        ] * 2
        assert inventory.charged == []

    def test_a_print_resumed_after_a_power_cut_is_charged_once(
        self, db_session, inventory, sent, report, work_engine
    ) -> None:
        job = sent()
        report("printing", 0.5, external_current_layer=20)
        report("standby")
        work_engine.drain()
        db_session.refresh(job)
        assert job.state is PrintJobState.FAILED
        report("printing", 0.5, external_current_layer=20, run_first_layer=20)

        report("complete", 1.0)
        work_engine.drain()

        assert inventory.charged == [(1, 30.0), (2, 10.0)]
        assert _stock(db_session).state is StockAttemptState.SETTLED

    def test_a_repeated_end_charges_nothing_more(
        self, inventory, sent, report, work_engine
    ) -> None:
        sent()
        report("complete", 1.0)
        work_engine.drain()

        report("complete", 1.0)
        work_engine.drain()

        assert len(inventory.charged) == 2


class TestStoppedPrint:
    def test_charges_what_the_toolpath_fed_by_its_last_layer(
        self, db_session, inventory, sent, report, work_engine
    ) -> None:
        sent()
        report("printing", 0.9, external_current_layer=1)

        report("cancelled", 0.0)
        work_engine.drain()

        assert inventory.charged == [(1, 10.0), (2, 10.0)]
        assert _stock(db_session).state is StockAttemptState.SETTLED

    def test_charges_its_progress_when_the_toolpath_has_no_layers(
        self, inventory, sent, report, work_engine
    ) -> None:
        sent(toolpath=b"M83\nT0\nG1 X1 E1\n")
        report("printing", 0.5, external_current_layer=1)

        report("error", 0.0)
        work_engine.drain()

        assert inventory.charged == [(1, 15.0), (2, 5.0)]

    def test_charges_its_progress_when_the_file_is_gone(
        self, inventory, sent, report, work_engine
    ) -> None:
        sent(stored=False)
        report("printing", 0.5, external_current_layer=1)

        report("cancelled", 0.0)
        work_engine.drain()

        assert inventory.charged == [(1, 15.0), (2, 5.0)]

    def test_charges_nothing_to_a_filament_it_never_reached(
        self, db_session, inventory, sent, report, work_engine
    ) -> None:
        sent(
            toolpath=b"M83\nT0\n; CHANGE_LAYER\nG1 X1 E1\n"
            b"; CHANGE_LAYER\nT1\nG1 X1 E1\n"
        )
        report("printing", 0.5, external_current_layer=1)

        report("cancelled", 0.0)
        work_engine.drain()

        assert inventory.charged == [(1, 30.0)]
        assert _stock(db_session).state is StockAttemptState.SETTLED

    def test_leaves_a_print_that_reported_no_progress_to_a_person(
        self, db_session, inventory, sent, report, work_engine
    ) -> None:
        sent()

        report("cancelled", 0.0)
        work_engine.drain()

        assert _receipts(db_session) == []
        assert _stock(db_session).state is StockAttemptState.TERMINAL


class TestAuthority:
    def test_charges_nothing_with_writing_off(
        self, db_session, inventory, sent, report, work_engine
    ) -> None:
        sent()
        runtime_config.set_spoolman_write_enabled(db_session, False)

        report("complete", 1.0)
        work_engine.drain()

        assert inventory.charged == []
        assert _receipts(db_session) == []
        assert _stock(db_session).state is StockAttemptState.TERMINAL

    def test_charges_nothing_for_an_unconfirmed_start(
        self, db_session, inventory, sent, report, work_engine
    ) -> None:
        job = sent(start_requested_at=None, start_confirmed_at=None)

        report("complete", 1.0)
        work_engine.drain()

        db_session.refresh(job)
        assert job.start_confirmed_at is None
        assert inventory.charged == []

    def test_charges_nothing_when_one_weight_is_unknown(
        self, db_session, inventory, sent, report, work_engine
    ) -> None:
        sent(demands={"1": "30", "2": None})

        report("complete", 1.0)
        work_engine.drain()

        assert inventory.charged == []
        assert _receipts(db_session) == []

    def test_charges_nothing_to_another_inventory(
        self, db_session, inventory, sent, report, work_engine
    ) -> None:
        sent()
        runtime_config.set_spoolman_config(
            db_session, base_url="http://other-spoolman.invalid"
        )

        report("complete", 1.0)
        work_engine.drain()

        assert inventory.charged == []

    def test_holds_a_debt_whose_inventory_changed_before_it_was_sent(
        self, db_session, inventory, sent, report, work_engine
    ) -> None:
        sent()
        report("complete", 1.0)
        runtime_config.set_spoolman_config(
            db_session, base_url="http://other-spoolman.invalid"
        )

        work_engine.drain()

        assert inventory.charged == []
        assert {row.state for row in _receipts(db_session)} == {State.NEEDS_REVIEW}
        assert Reason.INTERRUPTED_BEFORE_DISPATCH not in {
            row.reason for row in _receipts(db_session)
        }

    def test_leaves_a_printer_that_measures_to_its_own_accounting(
        self, db_session, inventory, make_printer, sent, hub, work_engine
    ) -> None:
        measuring = make_printer("Voron", provider=PrinterProvider.MOONRAKER)
        sent(measuring)

        asyncio.run(hub._sync_active_job(measuring.id, "complete", REMOTE, 1.0, {}))
        work_engine.drain()

        assert inventory.charged == []


class TestSending:
    def test_a_lost_answer_is_never_sent_again(
        self, db_session, inventory, sent, report, work_engine
    ) -> None:
        sent(spools={0: 1, 1: 1})
        inventory.loses_the_answer = True

        report("complete", 1.0)
        work_engine.drain()
        inventory.loses_the_answer = False
        work_engine.drain()

        assert inventory.charged == [(1, 40.0)]
        [receipt] = _receipts(db_session)
        assert (receipt.state, receipt.reason) == (
            State.NEEDS_REVIEW,
            Reason.DISPATCH_OUTCOME_UNKNOWN,
        )
        assert _stock(db_session).state is StockAttemptState.TERMINAL

    def test_an_absent_spoolman_can_be_tried_again(
        self, db_session, inventory, sent, report, work_engine
    ) -> None:
        sent()
        inventory.online = False
        report("complete", 1.0)
        work_engine.drain()
        assert [row.reason for row in _receipts(db_session)] == [
            Reason.PROVIDER_UNAVAILABLE
        ] * 2
        failed = db_session.exec(
            select(Job).where(Job.kind == JobKind.PRINTING_SPOOL_ESTIMATE)
        ).one()
        assert failed.state is JobState.FAILED

        inventory.online = True
        work_service.retry(failed.id, actor=build_user(db_session, superuser=True))
        work_engine.drain()

        assert inventory.charged == [(1, 30.0), (2, 10.0)]


class TestReview:
    def test_reconciling_the_last_estimate_releases_the_stock(
        self, db_session, inventory, sent, report, work_engine
    ) -> None:
        sent(spools={0: 1, 1: 1})
        inventory.loses_the_answer = True
        report("complete", 1.0)
        work_engine.drain()
        [receipt] = _receipts(db_session)
        receipt.flight_until = utcnow().replace(tzinfo=None) - timedelta(seconds=1)
        db_session.commit()

        etag = spool_consumption_admin.receipt_etag(
            spool_consumption_admin.read_receipt(db_session, receipt.id)
        )
        db_session.rollback()

        spool_consumption_admin.reconcile(
            db_session,
            build_user(db_session, superuser=True),
            receipt.id,
            EditPrecondition(if_match=etag),
            SpoolConsumptionResolution.ALREADY_ACCOUNTED,
        )

        assert _stock(db_session).state is StockAttemptState.SETTLED

    def test_reviewing_the_print_closes_its_unsent_estimates(
        self, db_session, inventory, sent, report, work_engine
    ) -> None:
        sent()
        report("complete", 1.0)
        actor = _actor(db_session)
        stock = _stock(db_session)

        spool_reservations.stage_accounting_review(
            db_session,
            actor,
            stock.id,
            expected_version=stock.version,
            resolutions=dict.fromkeys(
                (1, 2), SpoolConsumptionResolution.ADJUSTED_EXTERNALLY
            ),
        )
        db_session.commit()
        work_engine.drain()

        assert inventory.charged == []
        assert {row.state for row in _receipts(db_session)} == {State.RECONCILED}

    def test_printing_again_keeps_what_was_charged(
        self, db_session, inventory, sent, report, work_engine
    ) -> None:
        job = sent()
        report("printing", 0.5, external_current_layer=1)
        report("error", 0.0)
        work_engine.drain()
        db_session.refresh(job)

        production_attempts.retire_for_retry(db_session, job)
        db_session.commit()

        assert [(row.print_job_ref, row.state) for row in _receipts(db_session)] == [
            (None, State.APPLIED)
        ] * 2


LOADED, EMPTY = MaterialSlotState.LOADED, MaterialSlotState.EMPTY


class TestTrayThatTookOver:
    """The AMS ran out of a spool and went on with a tray nobody chose."""

    @pytest.fixture
    def switched(self, sent, report):
        """A one-spool print that went on with the third tray in its first layer."""

        def _switched(**job_fields: object) -> PrintJob:
            job = sent(spools={0: 1}, **job_fields)
            report("printing", 0.2, external_current_layer=1, active_feed="ams:0:0")
            report("printing", 0.4, external_current_layer=1, active_feed="ams:0:2")
            return job

        return _switched

    def test_charges_the_chosen_spool_only_what_it_fed(
        self, db_session, inventory, switched, report, work_engine
    ) -> None:
        switched()

        report("complete", 1.0)
        work_engine.drain()

        assert inventory.charged == [(1, 10.0)]
        assert _stock(db_session).state is StockAttemptState.SETTLED

    def test_asks_which_spool_was_in_the_other_tray(
        self, db_session, switched, report, work_engine
    ) -> None:
        switched()

        report("complete", 1.0)
        work_engine.drain()

        [unknown] = [row for row in _receipts(db_session) if row.feed_key]
        assert (unknown.spool_id, unknown.feed_key, unknown.grams) == (
            None,
            "ams:0:2",
            pytest.approx(20.0),
        )
        assert (unknown.state, unknown.reason) == (
            State.NEEDS_REVIEW,
            Reason.SPOOL_NOT_CHOSEN,
        )

    def test_splits_by_progress_when_the_file_is_gone(
        self, db_session, switched, report, work_engine
    ) -> None:
        switched(stored=False)

        report("complete", 1.0)
        work_engine.drain()

        assert _owed(db_session) == [
            (None, "ams:0:2", pytest.approx(18.0)),
            (1, None, pytest.approx(12.0)),
        ]

    def test_a_stopped_print_owes_nothing_after_its_last_position(
        self, db_session, switched, report, work_engine
    ) -> None:
        switched(stored=False)
        report("printing", 0.5, external_current_layer=2, active_feed="ams:0:2")

        report("cancelled", 0.0)
        work_engine.drain()

        assert _owed(db_session) == [
            (None, "ams:0:2", pytest.approx(3.0)),
            (1, None, pytest.approx(12.0)),
        ]

    def test_ignores_the_tray_shown_before_the_first_layer(
        self, inventory, sent, report, work_engine
    ) -> None:
        sent(spools={0: 1})
        report("printing", 0.0, external_current_layer=0, active_feed="ams:0:3")
        report("printing", 0.4, external_current_layer=1, active_feed="ams:0:0")

        report("complete", 1.0)
        work_engine.drain()

        assert inventory.charged == [(1, 30.0)]

    def test_a_tray_used_again_after_running_out_holds_another_spool(
        self, db_session, switched, report, work_engine
    ) -> None:
        switched(stored=False)
        report("printing", 0.6, external_current_layer=2, active_feed="ams:0:0")

        report("complete", 1.0)
        work_engine.drain()

        assert {feed: grams for _, feed, grams in _owed(db_session)} == {
            None: pytest.approx(12.0),
            "ams:0:2": pytest.approx(6.0),
            "ams:0:0": pytest.approx(12.0),
        }

    def test_printing_again_forgets_the_trays_of_the_last_try(
        self, db_session, switched, report, work_engine
    ) -> None:
        job = switched()
        report("error", 0.0)
        work_engine.drain()
        db_session.refresh(job)

        production_attempts.retire_for_retry(db_session, job)
        db_session.commit()

        assert db_session.exec(select(PrintJobFeedChange)).all() == []


class TestTraysOfSeveralFilaments:
    def test_a_change_between_chosen_trays_is_not_another_spool(
        self, db_session, inventory, sent, chosen_feeds, report, work_engine
    ) -> None:
        chosen_feeds(sent(), {0: "ams:0:0", 1: "ams:0:1"}, BLUE)
        for tray in (0, 1, 0, 1):
            report(
                "printing", 0.4, external_current_layer=1, active_feed=f"ams:0:{tray}"
            )

        report("complete", 1.0)
        work_engine.drain()

        assert inventory.charged == [(1, 30.0), (2, 10.0)]
        assert db_session.exec(select(PrintJobFeedChange)).all() == []

    def test_a_tray_of_one_color_takes_over_that_filament(
        self, db_session, inventory, sent, chosen_feeds, trays, report, work_engine
    ) -> None:
        chosen_feeds(sent(), {0: "ams:0:0", 1: "ams:0:1"}, BLUE)
        trays(tray2=(RED, LOADED))
        report("printing", 0.4, external_current_layer=1, active_feed="ams:0:2")

        report("complete", 1.0)
        work_engine.drain()

        assert inventory.charged == [(1, 10.0), (2, 10.0)]
        assert (None, "ams:0:2", pytest.approx(20.0)) in _owed(db_session)

    def test_an_empty_tray_tells_two_equal_filaments_apart(
        self, db_session, inventory, sent, chosen_feeds, trays, report, work_engine
    ) -> None:
        chosen_feeds(sent(), {0: "ams:0:0", 1: "ams:0:1"})
        trays(tray0=(RED, EMPTY), tray1=(RED, LOADED), tray2=(RED, LOADED))
        report("printing", 0.4, external_current_layer=1, active_feed="ams:0:2")

        report("complete", 1.0)
        work_engine.drain()

        assert inventory.charged == [(1, 10.0), (2, 10.0)]

    @pytest.mark.parametrize(
        "loaded",
        [
            {},
            {"tray2": ("#00FF00", LOADED)},
            {"tray0": (RED, LOADED), "tray2": (RED, LOADED)},
        ],
        ids=["unread tray", "another color", "two equal filaments"],
    )
    def test_leaves_the_print_to_a_person_when_nobody_can_tell(
        self,
        db_session,
        inventory,
        sent,
        chosen_feeds,
        trays,
        report,
        work_engine,
        loaded,
    ) -> None:
        chosen_feeds(sent(), {0: "ams:0:0", 1: "ams:0:1"})
        trays(**loaded)
        report("printing", 0.4, external_current_layer=1, active_feed="ams:0:2")

        report("complete", 1.0)
        work_engine.drain()

        assert inventory.charged == []
        assert _receipts(db_session) == []
        assert _stock(db_session).state is StockAttemptState.TERMINAL


class TestChoosingTheSpool:
    @pytest.fixture
    def unknown(self, db_session, inventory, sent, report, work_engine) -> int:
        """The receipt of a tray whose spool nobody has named yet."""
        sent(spools={0: 1})
        report("printing", 0.2, external_current_layer=1, active_feed="ams:0:0")
        report("printing", 0.4, external_current_layer=1, active_feed="ams:0:2")
        report("complete", 1.0)
        work_engine.drain()
        inventory.charged.clear()
        [receipt_id] = [row.id for row in _receipts(db_session) if row.feed_key]
        assert receipt_id is not None
        return receipt_id

    @pytest.fixture
    def choose(self, db_session, unknown):
        actor = build_user(db_session, superuser=True)
        etag = spool_consumption_admin.receipt_etag(
            spool_consumption_admin.read_receipt(db_session, unknown)
        )
        target = spoolman_editing.inventory_target(*spoolman_editing.read(db_session))
        db_session.rollback()

        def _choose(spool_id: int, *, target: str = target, etag: str = etag):
            return spool_consumption_admin.choose_spool(
                db_session,
                actor,
                unknown,
                EditPrecondition(if_match=etag),
                spool_id,
                target,
            )

        return _choose

    @pytest.mark.parametrize("spool_id", [7, 1], ids=["another", "the planned one"])
    def test_charges_the_named_spool_its_part(
        self, db_session, inventory, unknown, choose, work_engine, spool_id
    ) -> None:
        choose(spool_id)
        work_engine.drain()

        assert inventory.charged == [(spool_id, 20.0)]
        saved = db_session.get_one(
            SpoolConsumptionReceipt, unknown, populate_existing=True
        )
        assert (saved.state, saved.feed_key) == (State.APPLIED, "ams:0:2")

    def test_charges_once_when_two_people_answer(
        self, db_session, inventory, choose, work_engine
    ) -> None:
        choose(7)

        with pytest.raises(OperationError, match="edit_conflict"):
            choose(8)
        db_session.rollback()
        work_engine.drain()

        assert inventory.charged == [(7, 20.0)]

    def test_refuses_a_spool_picked_from_another_inventory(
        self, db_session, inventory, choose, work_engine
    ) -> None:
        with pytest.raises(OperationError, match="spool_selection_target_changed"):
            choose(7, target="spoolman:other")
        db_session.rollback()
        work_engine.drain()

        assert inventory.charged == []

    def test_refuses_with_writing_off(self, db_session, choose) -> None:
        runtime_config.set_spoolman_write_enabled(db_session, False)

        with pytest.raises(OperationError, match="spoolman_write_disabled"):
            choose(7)
