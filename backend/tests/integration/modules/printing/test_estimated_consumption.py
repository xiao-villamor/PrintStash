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

from app.core.time import utcnow
from app.db.models import (
    FileType,
    Job,
    JobKind,
    JobState,
    Printer,
    PrinterProvider,
    PrintJob,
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
    production_attempts,
    spool_consumption_admin,
    spool_reservations,
    spoolman_editing,
)
from app.modules.storage.storage_backend.runtime import get_backend
from app.modules.work import service as work_service
from app.schemas.editing import EditPrecondition
from tests.factories import build_file, build_model, build_print_job, build_user
from tests.factories.stock_reservations import build_sliced_demand

REMOTE = "plate.gcode.3mf"
PLATE = 1
WEIGHTS = {0: 30.0, 1: 10.0}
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
def report(hub, printer):
    """One report from the printer, as its connection delivers it."""

    def _report(state: str, progress: float = 0.0, **stats: object) -> None:
        asyncio.run(hub._sync_active_job(printer.id, state, REMOTE, progress, stats))

    return _report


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
