"""Sending a revision: who may ask, which revision is recorded, how it settles."""

import asyncio
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from unittest.mock import AsyncMock

import httpx
import pytest
from printstash_core.printers import Capability, LastRun, PrintArtifactFormat
from pydantic import JsonValue
from sqlmodel import Session, col, create_engine, delete, select

from app.core.errors import ErrorKind, OperationError
from app.core.time import utcnow
from app.db.migrate import run_migrations
from app.db.models import (
    ArtifactDerivative,
    CompatibilityPolicy,
    File,
    MaterialSource,
    Printer,
    PrinterDispatchLease,
    PrinterFile,
    PrintJob,
    PrintJobState,
    SpoolReservationAttempt,
    SpoolReservationPlan,
)
from app.db.session import (
    SQLiteSessionFactory,
    get_session_factory,
    override_session_factory,
)
from app.db.url import normalize_database_url
from app.modules.administration import runtime_config
from app.modules.printing import (
    dispatch_leases,
    fleet,
    materials,
    spoolman,
    spoolman_editing,
)
from app.modules.printing.dispatch import require_live_gcode, send_to_printer
from app.modules.printing.moonraker import MoonrakerClient
from app.modules.printing.printer_provider import (
    BaseProvider,
    ProviderCapabilities,
    ProviderError,
)
from app.modules.printing.remote_start import start_printer_file
from app.modules.storage.storage_backend.runtime import get_backend
from app.schemas.printers import PrintJobRead, SendToPrinter, StartPrinterFile
from tests.containers import fresh_postgres_database
from tests.factories import (
    a_stored_gcode_artifact,
    build_material_requirement,
    build_material_slot,
    build_metadata,
    build_printer,
    build_user,
)
from tests.factories.stock_reservations import build_plain_demand


class TestDispatchAuthority:
    def test_inactive_worker_actor_cannot_contact_a_printer(
        self, db_session, make_user, make_printer, make_model, make_file
    ):
        actor = make_user(superuser=True, active=False)
        printer = make_printer()
        model = make_model()
        artifact = make_file(model)
        contacted = []

        def unavailable(*args):
            contacted.append(args)
            raise AssertionError("dependencies must not be accessed before authority")

        with pytest.raises(OperationError) as raised:
            asyncio.run(
                send_to_printer(
                    printer.id,
                    SendToPrinter(file_id=artifact.id),
                    actor,
                    db_session,
                    provider_builder=unavailable,
                    backend_provider=unavailable,
                )
            )

        assert raised.value.kind is ErrorKind.FORBIDDEN
        assert contacted == []
        assert db_session.exec(select(PrintJob)).all() == []


class TestRequireLiveGcode:
    def test_returns_the_selected_revision(self, db_session, make_model, make_file):
        model = make_model()
        selected, _newer = make_file(model), make_file(model)
        file_id = selected.id
        db_session.expunge_all()

        artifact = require_live_gcode(db_session, file_id)

        assert artifact.id == file_id
        assert artifact.version == 1

    @pytest.mark.parametrize("filename", ["part.gcode", "part.stl"])
    def test_treats_a_trashed_revision_as_missing(
        self, db_session, make_model, make_file, filename
    ):
        artifact = make_file(make_model(), filename=filename, trashed=True)
        refusals = []

        for file_id in (artifact.id, 999_999):
            with pytest.raises(OperationError) as raised:
                require_live_gcode(db_session, file_id)
            refusals.append((raised.value.code, raised.value.kind))

        assert refusals == [("file_not_found", ErrorKind.NOT_FOUND)] * 2

    def test_refuses_a_live_revision_that_is_not_gcode(
        self, db_session, make_model, make_file
    ):
        artifact = make_file(make_model(), filename="part.stl")

        with pytest.raises(OperationError) as raised:
            require_live_gcode(db_session, artifact.id)

        assert raised.value.code == "file_not_gcode"
        assert raised.value.kind is ErrorKind.INVALID


class _LocalPrinter(BaseProvider):
    def __init__(self) -> None:
        self.capabilities = ProviderCapabilities(
            frozenset({Capability.UPLOAD, Capability.START}),
            frozenset({PrintArtifactFormat.GCODE_TEXT}),
        )
        self.state = "standby"
        self.lose_reply = False
        self.uploads: list[tuple[str, bytes]] = []
        self.starts: list[tuple[str, datetime | None, datetime | None]] = []

    async def last_run(self) -> LastRun:
        return LastRun(self.state, None)

    async def upload(
        self, local_path: Path, remote_filename: str
    ) -> dict[str, JsonValue]:
        self.uploads.append((remote_filename, local_path.read_bytes()))
        return {}

    async def start(self, remote_filename: str) -> dict[str, JsonValue]:
        with get_session_factory().session() as session:
            lease = session.exec(select(PrinterDispatchLease)).one()
            job = session.get_one(PrintJob, lease.job_id)
            self.starts.append(
                (remote_filename, job.start_requested_at, job.start_confirmed_at)
            )
        if self.lose_reply:
            raise ProviderError("lost reply", code=dispatch_leases.OUTCOME_UNKNOWN)
        return {}


class TestImmediateStart:
    @pytest.fixture
    def send(
        self, db_session, make_user, make_printer, stored
    ) -> Callable[[_LocalPrinter], PrintJobRead]:
        actor = make_user(superuser=True)
        printer = make_printer()
        artifact = stored("part.gcode", b"G28\n")
        payload = SendToPrinter(
            file_id=artifact.id, start_print=True, remote_filename="part"
        )

        def dispatch(provider: _LocalPrinter) -> PrintJobRead:
            return asyncio.run(
                send_to_printer(
                    printer.id,
                    payload,
                    actor,
                    db_session,
                    provider_builder=lambda _printer: provider,
                    backend_provider=get_backend,
                )
            )

        return dispatch

    def test_confirms_one_delivery_after_acknowledgement(self, send, db_session):
        provider = _LocalPrinter()

        result = send(provider)

        db_session.expire_all()
        job = db_session.exec(select(PrintJob)).one()
        assert result.id == job.id
        assert provider.uploads == [("part.gcode", b"G28\n")]
        assert job.start_requested_at is not None
        assert provider.starts == [("part.gcode", job.start_requested_at, None)]
        assert job.state is PrintJobState.STARTED
        assert job.start_confirmed_at is not None
        assert job.started_at == job.start_confirmed_at
        assert db_session.exec(select(PrinterDispatchLease)).all() == []

    @pytest.mark.parametrize(
        ("capabilities", "code"),
        [
            pytest.param(
                ProviderCapabilities(frozenset()),
                "operation_not_supported_for_provider",
                id="no-upload",
            ),
            pytest.param(
                ProviderCapabilities(
                    frozenset({Capability.UPLOAD}),
                    frozenset({PrintArtifactFormat.BGCODE_BINARY}),
                ),
                "artifact_format_not_supported",
                id="unsupported-format",
            ),
        ],
    )
    def test_rejects_unsupported_delivery_without_effects(
        self, send, db_session, capabilities, code
    ):
        provider = _LocalPrinter()
        provider.capabilities = capabilities

        with pytest.raises(OperationError) as raised:
            send(provider)

        assert (raised.value.code, raised.value.kind) == (code, ErrorKind.CONFLICT)
        assert provider.uploads == []
        assert provider.starts == []
        assert db_session.exec(select(PrintJob)).all() == []
        assert db_session.exec(select(PrinterDispatchLease)).all() == []
        assert db_session.exec(select(PrinterFile)).all() == []

    def test_withdraws_a_busy_send_without_delivery(self, send, db_session):
        provider = _LocalPrinter()
        provider.state = "printing"

        with pytest.raises(OperationError) as raised:
            send(provider)

        assert (raised.value.code, raised.value.kind) == (
            "printer_busy",
            ErrorKind.CONFLICT,
        )
        assert provider.uploads == []
        assert provider.starts == []
        assert db_session.exec(select(PrintJob)).all() == []
        assert db_session.exec(select(PrinterDispatchLease)).all() == []
        assert db_session.exec(select(PrinterFile)).all() == []

    def test_blocks_redelivery_after_a_lost_start_reply(self, send, db_session):
        provider = _LocalPrinter()
        provider.lose_reply = True

        with pytest.raises(OperationError) as lost:
            send(provider)
        with pytest.raises(OperationError) as retry:
            send(provider)

        assert (lost.value.code, lost.value.kind) == (
            dispatch_leases.OUTCOME_UNKNOWN,
            ErrorKind.UPSTREAM,
        )
        assert (retry.value.code, retry.value.kind) == (
            "printer_not_ready",
            ErrorKind.CONFLICT,
        )
        job = db_session.exec(select(PrintJob)).one()
        assert job.state is PrintJobState.FAILED
        assert job.error == dispatch_leases.OUTCOME_UNKNOWN
        assert not job.retryable
        assert job.start_requested_at is not None
        assert job.start_confirmed_at is None
        assert db_session.exec(select(PrinterDispatchLease)).one().job_id == job.id
        assert db_session.exec(select(PrinterFile)).one().file_id == job.file_id
        assert provider.uploads == [("part.gcode", b"G28\n")]
        assert provider.starts == [("part.gcode", job.start_requested_at, None)]


class TestSetupChangedBeforeStart:
    """The client was built for one setup, and an administrator saved another."""

    @staticmethod
    def _build_then_change(
        provider: _LocalPrinter,
    ) -> Callable[[Printer], _LocalPrinter]:
        def build(printer: Printer) -> _LocalPrinter:
            with get_session_factory().session() as session:
                row = session.get_one(Printer, printer.id)
                row.provider_variant = "anycubic_rinkhals"
                session.add(row)
                session.commit()
            return provider

        return build

    def test_a_sent_file_is_not_started(
        self, db_session, make_user, make_printer, stored
    ):
        artifact = stored("part.gcode", b"G28\n")
        provider = _LocalPrinter()

        with pytest.raises(OperationError) as raised:
            asyncio.run(
                send_to_printer(
                    make_printer().id,
                    SendToPrinter(file_id=artifact.id, start_print=True),
                    make_user(superuser=True),
                    db_session,
                    provider_builder=self._build_then_change(provider),
                    backend_provider=get_backend,
                )
            )

        self._assert_not_started(raised.value, provider, db_session)

    def test_a_file_on_the_printer_is_not_started(
        self, db_session, make_user, make_printer
    ):
        provider = _LocalPrinter()

        with pytest.raises(OperationError) as raised:
            asyncio.run(
                start_printer_file(
                    make_printer().id,
                    StartPrinterFile(remote_filename="part.gcode"),
                    make_user(superuser=True),
                    db_session,
                    provider_builder=self._build_then_change(provider),
                )
            )

        self._assert_not_started(raised.value, provider, db_session)

    @staticmethod
    def _assert_not_started(
        refusal: OperationError, provider: _LocalPrinter, session: Session
    ) -> None:
        assert (refusal.code, refusal.kind) == ("printer_not_ready", ErrorKind.CONFLICT)
        assert provider.starts == []
        session.expire_all()
        assert session.exec(select(PrintJob)).one().start_requested_at is None
        assert session.exec(select(PrinterDispatchLease)).all() == []


class TestSendingAnotherMachinesFile:
    @pytest.fixture
    def file(self, stored) -> File:
        return stored("part.gcode", b"G28\n")

    @pytest.fixture
    def mk4(self, db_session, file) -> Printer:
        build_metadata(db_session, file, printer_model="Voron 2.4")
        build_printer(db_session, "Voron", model_name="Voron 2.4")
        return build_printer(db_session, "Prusa", model_name="MK4")

    @pytest.fixture
    def send(self, db_session, make_user, file, mk4):
        actor = make_user(superuser=True)

        def dispatch(provider: _LocalPrinter, **choice) -> PrintJobRead:
            return asyncio.run(
                send_to_printer(
                    mk4.id,
                    SendToPrinter(file_id=file.id, start_print=True, **choice),
                    actor,
                    db_session,
                    provider_builder=lambda _printer: provider,
                    backend_provider=get_backend,
                )
            )

        return dispatch

    @pytest.mark.parametrize("policy", list(CompatibilityPolicy))
    def test_is_refused_until_a_person_accepts(self, send, db_session, policy):
        provider = _LocalPrinter()

        with pytest.raises(OperationError) as raised:
            send(provider, compatibility_policy=policy)

        assert (raised.value.code, raised.value.kind) == (
            "material_mismatch_confirmation_required",
            ErrorKind.CONFLICT,
        )
        assert (provider.uploads, provider.starts) == ([], [])
        assert db_session.exec(select(PrintJob)).all() == []

    def test_starts_once_accepted(self, send, db_session, file, mk4):
        provider = _LocalPrinter()
        evidence = materials.compatibility_for_printer(
            db_session, file.id, mk4.id
        ).compatibility_confirmation

        job = send(
            provider,
            compatibility_policy=CompatibilityPolicy.ALLOW_MISMATCH,
            compatibility_confirmation=evidence,
        )

        saved = db_session.get_one(SpoolReservationPlan, job.id)
        assert len(provider.starts) == 1
        assert saved.compatibility_confirmation == evidence


class TestSendingToAStation:
    @pytest.mark.parametrize(
        ("filaments", "refusal"),
        [
            pytest.param(("PLA",), None, id="one"),
            pytest.param(("PLA", "PETG"), "feed_mapping_unsupported", id="several"),
            pytest.param((), "feed_state_unknown", id="not-recorded"),
        ],
    )
    def test_a_cfs_gets_one_filament_only(
        self, db_session, make_user, stored, filaments, refusal
    ):
        printer = build_printer(db_session, "K2")
        build_material_slot(
            db_session,
            printer,
            slot_key="creality_cfs:1:A",
            source=MaterialSource.CREALITY_CFS,
        )
        file = stored("part.gcode", b"G28\n")
        for index, material in enumerate(filaments):
            build_material_requirement(
                db_session, file, tool_index=index, material_type=material
            )
        provider = _LocalPrinter()
        outcome = None

        try:
            asyncio.run(
                send_to_printer(
                    printer.id,
                    SendToPrinter(file_id=file.id, start_print=True),
                    make_user(superuser=True),
                    db_session,
                    provider_builder=lambda _printer: provider,
                    backend_provider=get_backend,
                )
            )
        except OperationError as exc:
            outcome = exc.code

        assert outcome == refusal
        assert len(provider.starts) == (1 if refusal is None else 0)


class TestUploadSettlement:
    @pytest.fixture
    def artifact(self, stored):
        return stored("part.gcode", b"G28\n")

    @pytest.fixture
    def send_upload_only(
        self, client, auth_headers, db_session, artifact, make_printer, monkeypatch
    ):
        """Upload without starting, running a callback while the printer receives it."""

        def send(during_upload: Callable[[Session], None] = lambda _session: None):
            async def upload(*_args, **_kwargs):
                with get_session_factory().session() as session:
                    during_upload(session)
                    session.commit()
                return {"result": "ok"}

            monkeypatch.setattr(MoonrakerClient, "upload_gcode", upload)
            response = client.post(
                f"/api/v1/printers/{make_printer().id}/send",
                headers=auth_headers,
                json={"file_id": artifact.id, "start_print": False},
            )
            assert response.status_code == 200, response.text
            db_session.expire_all()
            return db_session.get_one(PrintJob, response.json()["id"])

        return send

    def test_completes_only_the_upload_it_sent(
        self, artifact, make_printer, make_print_job, send_upload_only
    ):
        other = make_print_job(
            artifact, printer=make_printer(), state=PrintJobState.UPLOADING
        )

        sent = send_upload_only()

        assert (sent.file_id, sent.model_id) == (artifact.id, artifact.model_id)
        assert sent.state is PrintJobState.COMPLETED
        assert sent.finished_at is not None
        assert other.state is PrintJobState.UPLOADING
        assert other.finished_at is None

    def test_preserves_an_outcome_settled_during_the_upload(self, send_upload_only):
        def settle(session):
            job_id = session.exec(select(PrinterDispatchLease.job_id)).one()
            attempt = dispatch_leases.DispatchAttempt(job_id, 0)
            assert dispatch_leases.fail(
                session, attempt, dispatch_leases.OUTCOME_UNKNOWN
            )

        sent = send_upload_only(settle)

        assert sent.state is PrintJobState.FAILED
        assert sent.error == dispatch_leases.OUTCOME_UNKNOWN


def _trash(session: Session, file_id: int) -> None:
    session.get_one(File, file_id).deleted_at = utcnow()


def _purge(session: Session, file_id: int) -> None:
    session.exec(
        delete(ArtifactDerivative).where(col(ArtifactDerivative.file_id) == file_id)
    )
    session.delete(session.get_one(File, file_id))


class TestStockAdmission:
    @pytest.mark.parametrize("withdraw", [_trash, _purge])
    def test_reports_a_revision_withdrawn_during_admission_as_a_conflict(
        self,
        client,
        auth_headers,
        db_session,
        stored,
        make_printer,
        monkeypatch,
        withdraw,
    ):
        """Losing the race is a retryable conflict, not a missing revision."""
        artifact = stored(
            "part.gcode",
            b"G28\n",
            metadata={"filament_weight_g": 60, "material_type": "PLA"},
        )
        build_plain_demand(db_session, artifact, 60)
        printer = make_printer()
        file_id, printer_id = artifact.id, printer.id
        runtime_config.set_spoolman_config(
            db_session, base_url="http://spoolman.invalid"
        )
        runtime_config.set_spoolman_enabled(db_session, True)
        target = spoolman_editing.inventory_target(*spoolman_editing.read(db_session))
        contacted = []

        async def withdraw_while_observing(_transport, request):
            contacted.append(request.url.host)
            with get_session_factory().session() as session:
                withdraw(session, file_id)
                session.commit()
            return httpx.Response(
                200,
                json=[
                    {
                        "id": 3,
                        "archived": False,
                        "remaining_weight": 100,
                        "filament": {
                            "id": 8,
                            "material": "PLA",
                            "name": "Red PLA",
                            "color_hex": "FF0000",
                        },
                    }
                ],
                request=request,
            )

        monkeypatch.setattr(
            httpx.AsyncHTTPTransport, "handle_async_request", withdraw_while_observing
        )

        response = client.post(
            f"/api/v1/printers/{printer_id}/send",
            headers=auth_headers,
            json={
                "file_id": file_id,
                "start_print": True,
                "spool_id": 3,
                "spool_filament_id": 8,
                "spool_selection_target": target,
            },
        )

        assert response.status_code == 409, response.text
        assert response.json()["detail"] == "stock_selection_changed"
        assert contacted == ["spoolman.invalid"]
        for table in (
            PrintJob,
            PrinterDispatchLease,
            SpoolReservationPlan,
            SpoolReservationAttempt,
        ):
            assert db_session.exec(select(table)).all() == []


class TestStockLock:
    @pytest.mark.postgres
    def test_a_purge_after_the_recheck_is_still_a_conflict(self, monkeypatch):
        """PostgreSQL lets a purge commit while the send holds the stock lock."""
        url = fresh_postgres_database("stock_send")
        run_migrations(url)
        engine = create_engine(
            normalize_database_url(url),
            connect_args={"options": "-c lock_timeout=5000"},
        )
        override_session_factory(SQLiteSessionFactory(engine))
        lock_admission = fleet.lock_admission
        provider = _LocalPrinter()

        def purge_after_lock(*args, **kwargs):
            proof = lock_admission(*args, **kwargs)
            with Session(engine) as purge:
                _purge(purge, file_id)
                purge.commit()
            return proof

        monkeypatch.setattr(fleet, "lock_admission", purge_after_lock)
        monkeypatch.setattr(
            spoolman.SpoolmanClient,
            "list_spools",
            AsyncMock(
                return_value=[
                    {
                        "id": 3,
                        "filament": {"id": 8, "material": "PLA"},
                        "remaining_weight": 100,
                    }
                ]
            ),
        )
        try:
            with Session(engine) as session:
                actor = build_user(session, superuser=True)
                printer = build_printer(session)
                artifact = a_stored_gcode_artifact(session, "Contended stock")
                assert artifact.id is not None
                assert printer.id is not None
                file_id = artifact.id
                build_plain_demand(session, artifact, 60)
                runtime_config.set_spoolman_config(
                    session, base_url="http://spoolman.invalid"
                )
                runtime_config.set_spoolman_enabled(session, True)
                payload = SendToPrinter(
                    file_id=file_id,
                    start_print=True,
                    spool_id=3,
                    spool_filament_id=8,
                    spool_selection_target=spoolman_editing.inventory_target(
                        *spoolman_editing.read(session)
                    ),
                )
                session.commit()

                with pytest.raises(OperationError) as raised:
                    asyncio.run(
                        send_to_printer(
                            printer.id,
                            payload,
                            actor,
                            session,
                            provider_builder=lambda _printer: provider,
                            backend_provider=get_backend,
                        )
                    )

                assert (raised.value.code, raised.value.kind) == (
                    "stock_selection_changed",
                    ErrorKind.CONFLICT,
                )
                session.rollback()
                for table in (PrintJob, PrinterDispatchLease, SpoolReservationPlan):
                    assert session.exec(select(table)).all() == []
        finally:
            engine.dispose()


class TestSlicedDispatch:
    @pytest.mark.parametrize("delivery", ["send", "queue", "batch"])
    @pytest.mark.parametrize(
        ("plate", "code"),
        [(None, "plate_selection_required"), (99, "embedded_gcode_not_found")],
    )
    def test_refuses_unresolved_plate_before_recording_work(
        self,
        client,
        auth_headers,
        db_session,
        stored,
        make_printer,
        delivery,
        plate,
        code,
    ):
        from tests.fixtures.three_mf_projects import build_sliced_project

        artifact = stored("project.gcode.3mf", build_sliced_project())
        printer = make_printer()
        payload = {"file_id": artifact.id, "plate_index": plate}
        if delivery == "send":
            url = f"/api/v1/printers/{printer.id}/send"
        else:
            payload.update({"strategy": "manual", "printer_id": printer.id})
            url = (
                "/api/v1/fleet/queue"
                if delivery == "queue"
                else "/api/v1/fleet/batches"
            )
            if delivery == "batch":
                payload["quantity"] = 2
        response = client.post(url, headers=auth_headers, json=payload)
        assert response.status_code == 400, response.text
        assert response.json()["detail"] == code
        assert db_session.exec(select(PrintJob)).all() == []

    def test_refuses_a_plate_on_plain_gcode(
        self, client, auth_headers, stored, make_printer
    ):
        artifact = stored("part.gcode", b"G28\n")
        printer = make_printer()
        response = client.post(
            f"/api/v1/printers/{printer.id}/send",
            headers=auth_headers,
            json={"file_id": artifact.id, "plate_index": 1},
        )
        assert response.status_code == 400, response.text
        assert response.json()["detail"] == "plate_not_supported"
