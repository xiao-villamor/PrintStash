"""Sending a revision: who may ask, which revision is recorded, how it settles."""

import asyncio
from collections.abc import Callable
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from printstash_core.printers import Capability, PrintArtifactFormat
from sqlmodel import Session, create_engine, delete, select

from app.core.errors import ErrorKind, OperationError
from app.core.time import utcnow
from app.db.migrate import run_migrations
from app.db.models import (
    ArtifactDerivative,
    File,
    PrinterDispatchLease,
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
from app.modules.printing import dispatch_leases, fleet, spoolman, spoolman_editing
from app.modules.printing.dispatch import require_live_gcode, send_to_printer
from app.modules.printing.moonraker import MoonrakerClient
from app.modules.printing.printer_provider import ProviderCapabilities
from app.modules.storage.storage_backend.runtime import get_backend
from app.schemas.printers import SendToPrinter
from tests.containers import fresh_postgres_database
from tests.factories import a_stored_gcode_artifact, build_printer, build_user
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
        delete(ArtifactDerivative).where(ArtifactDerivative.file_id == file_id)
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
        provider = SimpleNamespace(
            capabilities=ProviderCapabilities(
                frozenset({Capability.UPLOAD, Capability.START}),
                frozenset({PrintArtifactFormat.GCODE_TEXT}),
            )
        )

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
