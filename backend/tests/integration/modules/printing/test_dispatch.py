"""Dispatch enforces actor authority before touching a provider outside HTTP."""

import asyncio

import httpx
import pytest
from sqlmodel import select

from app.core.errors import ErrorKind, OperationError
from app.core.time import utcnow
from app.db.models import (
    File,
    PrinterDispatchLease,
    PrintJob,
    SpoolReservationAttempt,
    SpoolReservationPlan,
)
from app.db.session import get_session_factory
from app.modules.administration import runtime_config
from app.modules.printing import spoolman_editing
from app.modules.printing.dispatch import send_to_printer
from app.schemas.printers import SendToPrinter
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


class TestStockAdmission:
    def test_reports_a_revision_trashed_during_admission_as_a_conflict(
        self, client, auth_headers, db_session, stored, make_printer, monkeypatch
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

        async def trash_while_observing(_transport, request):
            contacted.append(request.url.host)
            with get_session_factory().session() as session:
                session.get_one(File, file_id).deleted_at = utcnow()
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
            httpx.AsyncHTTPTransport, "handle_async_request", trash_while_observing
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
