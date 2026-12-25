"""A bound send can be resolved before admission or after its outcome is known."""

from collections.abc import Callable
from dataclasses import dataclass
from unittest.mock import AsyncMock

import httpx
import pytest
from printstash_core.printers.models import PrusaLinkConfig
from printstash_core.printers.prusalink import PrusaLinkClient
from sqlmodel import Session, select

from app.core.errors import OperationError
from app.db.models import (
    FileType,
    PrinterDispatchLease,
    PrinterProvider,
    PrinterStatus,
    PrintJob,
    PrintJobState,
    SpoolReservationAttempt,
    StockAttemptState,
    User,
)
from app.db.models.spool_consumption import SpoolConsumptionResolution
from app.db.session import get_session_factory
from app.modules.printing import (
    dispatch_leases,
    fleet,
    spool_reservations,
    spoolman,
    spoolman_editing,
)
from app.modules.printing.dispatch import send_to_printer
from app.modules.printing.printer_jobs import (
    dispatch_next,
    reconcile_stranded_dispatches,
)
from app.modules.printing.printer_provider import PrusaLinkProvider
from app.modules.storage.storage_backend.runtime import get_backend
from app.schemas.fleet import QueueJobCreate
from app.schemas.printers import SendToPrinter
from tests.factories.stock_reservations import build_plain_demand


@dataclass
class PrusaDispatch:
    printer_id: int
    operator_id: int
    file_id: int
    target: str
    delivery: str
    start_posts: int = 0
    uploaded: bool = False
    during_discovery: Callable[[], None] | None = None
    during_post: Callable[[], None] | None = None
    timeout_on: str | None = None

    async def transport(self, request: httpx.Request) -> httpx.Response:
        if request.method == "GET" and request.url.path == "/api/v1/storage":
            if self.uploaded:
                if self.during_discovery is not None:
                    self.during_discovery()
                if self.timeout_on == "discovery":
                    raise httpx.ReadTimeout("Storage lookup timed out", request=request)
            return httpx.Response(
                200, json={"storage_list": [{"path": "/usb", "available": True}]}
            )
        if request.method == "GET" and request.url.path == "/api/v1/status":
            return httpx.Response(200, json={"printer": {"state": "IDLE"}})
        if request.method == "GET" and request.url.path == "/api/v1/job":
            return httpx.Response(404)
        if request.method == "PUT" and request.url.path.startswith(
            "/api/v1/files/usb/"
        ):
            self.uploaded = True
            return httpx.Response(204)
        if request.method == "POST" and request.url.path.startswith(
            "/api/v1/files/usb/"
        ):
            self.start_posts += 1
            if self.during_post is not None:
                self.during_post()
            if self.timeout_on == "post":
                raise httpx.ReadTimeout(
                    "Start acknowledgement timed out", request=request
                )
            return httpx.Response(204)
        raise AssertionError(
            f"Unexpected PrusaLink request {request.method} {request.url.path}"
        )

    async def run(self) -> str | None:
        provider = PrusaLinkProvider(
            PrusaLinkClient(
                PrusaLinkConfig("http://printer.test", "api_key", api_key="fixture"),
                transport=httpx.MockTransport(self.transport),
            )
        )
        plan = dict(
            file_id=self.file_id,
            spool_id=7,
            spool_filament_id=42,
            spool_selection_target=self.target,
        )
        factory = get_session_factory()
        with factory.scoped_session() as session:
            user = session.get_one(User, self.operator_id)
            if self.delivery == "direct":
                try:
                    await send_to_printer(
                        self.printer_id,
                        SendToPrinter.model_validate({**plan, "start_print": True}),
                        user,
                        session,
                        provider_builder=lambda _: provider,
                        backend_provider=get_backend,
                    )
                except OperationError as exc:
                    return exc.code
                return None

            payload = QueueJobCreate.model_validate(
                {**plan, "printer_id": self.printer_id}
            )
            observation = await fleet.observe_admission(
                session,
                user,
                file_id=self.file_id,
                plate_index=None,
                plan=payload.requested_plan(),
                selection_target=self.target,
            )
            job = fleet.enqueue_job(session, payload, user, stock=observation)
            job_id = job.id
        assert await dispatch_next(lambda _: provider) == job_id
        return None


@pytest.fixture(params=["direct", "queue"])
def prusa_dispatch(
    request,
    threaded_hub_db,
    db_session,
    operator,
    stored,
    make_system_config,
    make_printer,
    monkeypatch,
) -> PrusaDispatch:
    system = make_system_config(
        spoolman_enabled=True, spoolman_base_url="http://stock.test"
    )
    printer = make_printer(
        provider=PrinterProvider.PRUSALINK,
        status=PrinterStatus.READY,
    )
    artifact = stored("part.gcode", b"G28\n", file_type=FileType.GCODE)
    build_plain_demand(db_session, artifact, 60)
    edit, _ = spoolman_editing.read(db_session)
    target = spoolman_editing.inventory_target(edit, system)
    assert target is not None
    assert printer.id and operator.id and artifact.id
    monkeypatch.setattr(
        spoolman.SpoolmanClient,
        "list_spools",
        AsyncMock(
            return_value=[
                {
                    "id": 7,
                    "filament": {"id": 42, "material": "PLA"},
                    "remaining_weight": 100,
                }
            ]
        ),
    )
    return PrusaDispatch(printer.id, operator.id, artifact.id, target, request.param)


def _dispatch_job(session: Session, dispatch: PrusaDispatch) -> PrintJob:
    return session.exec(
        select(PrintJob).where(PrintJob.printer_id == dispatch.printer_id)
    ).one()


class TestResolveActiveJobPublication:
    @pytest.mark.asyncio
    async def test_expired_upload_lease_prevents_publication(
        self, prusa_dispatch: PrusaDispatch
    ) -> None:
        def expire_before_publication() -> None:
            with get_session_factory().scoped_session() as session:
                job = _dispatch_job(session, prusa_dispatch)
                lease = session.get_one(PrinterDispatchLease, prusa_dispatch.printer_id)
                assert lease.job_id == job.id and job.start_requested_at is None
                lease.acquired_at -= dispatch_leases.DISPATCH_LEASE_MAX_AGE
                session.commit()

        prusa_dispatch.during_discovery = expire_before_publication
        code = await prusa_dispatch.run()
        assert prusa_dispatch.start_posts == 0
        if prusa_dispatch.delivery == "direct":
            assert code == "dispatch_interrupted_before_start"
        else:
            assert reconcile_stranded_dispatches() == 1
        with get_session_factory().scoped_session() as session:
            job = _dispatch_job(session, prusa_dispatch)
            assert job.state is PrintJobState.FAILED
            assert job.error == "dispatch_interrupted_before_start"
            assert job.start_requested_at is None
            assert session.get(PrinterDispatchLease, prusa_dispatch.printer_id) is None
            assert session.exec(select(SpoolReservationAttempt)).all() == []

    @pytest.mark.asyncio
    async def test_operator_resolution_during_storage_discovery_prevents_start(
        self,
        prusa_dispatch: PrusaDispatch,
    ) -> None:
        def resolve_before_publication() -> None:
            with get_session_factory().scoped_session() as session:
                job = _dispatch_job(session, prusa_dispatch)
                assert job.id is not None
                operator = session.get_one(User, prusa_dispatch.operator_id)
                fleet.resolve_active_job(session, job.id, "cancelled", operator)

        prusa_dispatch.during_discovery = resolve_before_publication
        await prusa_dispatch.run()

        assert prusa_dispatch.start_posts == 0
        with get_session_factory().scoped_session() as session:
            job = _dispatch_job(session, prusa_dispatch)
            assert job.state is PrintJobState.CANCELLED
            assert job.start_requested_at is None
            assert session.get(PrinterDispatchLease, prusa_dispatch.printer_id) is None
            assert session.exec(select(SpoolReservationAttempt)).all() == []

    @pytest.mark.asyncio
    async def test_admitted_start_blocks_active_resolution(
        self,
        prusa_dispatch: PrusaDispatch,
    ) -> None:
        def resolve_after_admission() -> None:
            with get_session_factory().scoped_session() as session:
                job = _dispatch_job(session, prusa_dispatch)
                assert job.id is not None
                assert job.start_requested_at is not None
                operator = session.get_one(User, prusa_dispatch.operator_id)
                with pytest.raises(fleet.FleetError) as resolution:
                    fleet.resolve_active_job(session, job.id, "failed", operator)
                assert resolution.value.code == "start_unanswered"
                session.rollback()

                assert (
                    _dispatch_job(session, prusa_dispatch).state
                    is PrintJobState.UPLOADING
                )
                assert (
                    session.get(PrinterDispatchLease, prusa_dispatch.printer_id)
                    is not None
                )
                attempt = session.exec(select(SpoolReservationAttempt)).one()
                assert attempt.id is not None
                assert attempt.state is StockAttemptState.COMMAND_PENDING
                actor = spool_reservations.StockActor(
                    prusa_dispatch.operator_id, operator.auth_version
                )
                assert spool_reservations.read_accounting(session, actor) == ()
                with pytest.raises(OperationError) as accounting:
                    spool_reservations.stage_accounting_review(
                        session,
                        actor,
                        attempt.id,
                        expected_version=attempt.version,
                        resolutions={
                            7: SpoolConsumptionResolution.NO_ADJUSTMENT_NEEDED
                        },
                    )
                assert accounting.value.code == "stock_accounting_not_reviewable"

        prusa_dispatch.during_post = resolve_after_admission
        await prusa_dispatch.run()

        assert prusa_dispatch.start_posts == 1
        with get_session_factory().scoped_session() as session:
            assert _dispatch_job(session, prusa_dispatch).state is PrintJobState.STARTED

    @pytest.mark.asyncio
    async def test_storage_discovery_timeout_releases_stock(
        self, prusa_dispatch: PrusaDispatch
    ) -> None:
        prusa_dispatch.timeout_on = "discovery"
        code = await prusa_dispatch.run()
        if prusa_dispatch.delivery == "direct":
            assert code == "provider_timeout"

        assert prusa_dispatch.start_posts == 0
        with get_session_factory().scoped_session() as session:
            job = _dispatch_job(session, prusa_dispatch)
            assert job.state is PrintJobState.FAILED
            assert job.error == "provider_timeout"
            assert job.start_requested_at is None
            assert session.get(PrinterDispatchLease, prusa_dispatch.printer_id) is None
            assert session.exec(select(SpoolReservationAttempt)).all() == []

    @pytest.mark.asyncio
    async def test_start_post_timeout_preserves_stock(
        self, prusa_dispatch: PrusaDispatch
    ) -> None:
        prusa_dispatch.timeout_on = "post"
        code = await prusa_dispatch.run()
        if prusa_dispatch.delivery == "direct":
            assert code == dispatch_leases.OUTCOME_UNKNOWN

        assert prusa_dispatch.start_posts == 1
        with get_session_factory().scoped_session() as session:
            job = _dispatch_job(session, prusa_dispatch)
            assert job.state is PrintJobState.FAILED
            assert job.error == dispatch_leases.OUTCOME_UNKNOWN
            assert job.start_requested_at is not None
            assert not job.retryable
            assert (
                session.get_one(PrinterDispatchLease, prusa_dispatch.printer_id).job_id
                == job.id
            )
            assert (
                session.exec(select(SpoolReservationAttempt)).one().state
                is StockAttemptState.COMMAND_PENDING
            )
