"""Pausing, resuming, and cancelling a print that is already running.

These are the only endpoints that change what a machine is physically doing, so every one
of them is gated on the operator role and every one of them can fail at the printer rather
than in the app. Those two failure sources answer differently on purpose: a 403 is the
app's decision and retrying will not help, while a provider error is the printer's and it
might. Collapsing them into one code would leave an operator unable to tell "not allowed"
from "not reachable" while a print is burning filament.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import timedelta
from unittest.mock import AsyncMock, patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from printstash_core.printers import PrintCommandFailure
from sqlmodel import Session

from app.core.time import utcnow
from app.db.models import (
    FileType,
    OperatorGateState,
    PrinterDispatchLease,
    PrinterProvider,
    PrintJob,
    PrintJobState,
)
from app.db.session import get_session, get_session_factory
from app.modules.printing import restored_jobs
from app.modules.printing.printer_provider import ProviderError
from tests.factories import (
    a_gcode_artifact,
    build_file,
    build_model,
    build_print_job,
    build_printer,
)


class TestPrinterControl:
    def test_pause_requires_auth(self, client: TestClient, db_session: Session):
        p = build_printer(
            db_session, name="Ender 3", moonraker_url="http://10.0.0.1:7125"
        )
        resp = client.post(f"/api/v1/printers/{p.id}/pause")
        assert resp.status_code == 401

    def test_pause_sends_to_moonraker(
        self, client: TestClient, auth_headers, db_session: Session
    ):
        p = build_printer(
            db_session, name="Ender 3", moonraker_url="http://10.0.0.1:7125"
        )

        with patch(
            "app.modules.printing.printer_provider.MoonrakerProvider.pause",
            new_callable=AsyncMock,
        ) as mock_pause:
            mock_pause.return_value = {"result": "ok"}
            resp = client.post(f"/api/v1/printers/{p.id}/pause", headers=auth_headers)
            assert resp.status_code == 200
            assert resp.json() == {"ok": True}
            mock_pause.assert_called_once()

    def test_resume_sends_to_moonraker(
        self, client: TestClient, auth_headers, db_session: Session
    ):
        p = build_printer(
            db_session, name="Ender 3", moonraker_url="http://10.0.0.1:7125"
        )

        with patch(
            "app.modules.printing.printer_provider.MoonrakerProvider.resume",
            new_callable=AsyncMock,
        ) as mock_resume:
            mock_resume.return_value = {"result": "ok"}
            resp = client.post(f"/api/v1/printers/{p.id}/resume", headers=auth_headers)
            assert resp.status_code == 200
            assert resp.json() == {"ok": True}

    def test_cancel_sends_to_moonraker(
        self, client: TestClient, auth_headers, db_session: Session
    ):
        p = build_printer(
            db_session, name="Ender 3", moonraker_url="http://10.0.0.1:7125"
        )

        with patch(
            "app.modules.printing.printer_provider.MoonrakerProvider.cancel",
            new_callable=AsyncMock,
        ) as mock_cancel:
            mock_cancel.return_value = {"result": "ok"}
            resp = client.post(f"/api/v1/printers/{p.id}/cancel", headers=auth_headers)
            assert resp.status_code == 200
            assert resp.json() == {"ok": True}

    def test_cancel_marks_active_job_cancelled_without_polling_transition(
        self, client: TestClient, auth_headers, db_session: Session
    ):
        p = build_printer(
            db_session,
            name="OctoPrint",
            provider="octoprint",
            octoprint_url="http://octo",
            octoprint_api_key="key",
        )
        model = build_model(db_session, name="Cancel", slug="cancel-job", hash="c" * 64)
        file = build_file(
            db_session,
            model,
            path="/data/cube.gcode",
            filename="cube.gcode",
            file_type=FileType.GCODE,
            version=1,
            size_bytes=10,
            sha256="d" * 64,
        )
        job = build_print_job(
            db_session,
            file,
            printer_id=p.id,
            remote_filename="cube.gcode",
            state=PrintJobState.PRINTING,
            actual_duration_s=900,
            filament_used_g=25,
            production_rates={
                "currency": "USD",
                "machine_per_hour": 2,
                "material_per_kg": 20,
                "slicer_seconds": 7200,
                "slicer_grams": 200,
            },
        )

        with patch(
            "app.modules.printing.printer_provider.OctoPrintProvider.cancel",
            new_callable=AsyncMock,
            return_value={"ok": True},
        ):
            resp = client.post(f"/api/v1/printers/{p.id}/cancel", headers=auth_headers)

        assert resp.status_code == 200
        db_session.refresh(job)
        assert job.state == PrintJobState.CANCELLED
        assert job.finished_at is not None
        assert job.finish_time_known
        assert job.production_cost == {
            "currency": "USD",
            "material": 0.5,
            "machine": 0.5,
            "total": 1.0,
            "estimated": False,
        }

    def test_cancel_frees_the_printer_a_restore_reserved(
        self, client: TestClient, auth_headers, db_session: Session
    ):
        printer = build_printer(db_session, moonraker_url="http://10.0.0.1:7125")
        job = build_print_job(
            db_session,
            a_gcode_artifact(db_session, "Cancelled after a restore"),
            printer=printer,
            state=PrintJobState.PRINTING,
        )
        restored_jobs.hold_all(db_session)
        db_session.commit()
        assert db_session.get(PrinterDispatchLease, printer.id) is not None

        with patch(
            "app.modules.printing.printer_provider.MoonrakerProvider.cancel",
            new_callable=AsyncMock,
            return_value={"result": "ok"},
        ):
            response = client.post(
                f"/api/v1/printers/{printer.id}/cancel", headers=auth_headers
            )

        assert response.status_code == 200, response.text
        db_session.expire_all()
        assert db_session.get_one(PrintJob, job.id).state is PrintJobState.CANCELLED
        assert db_session.get(PrinterDispatchLease, printer.id) is None

    @pytest.mark.parametrize(
        ("said", "kept"),
        [
            (OperatorGateState.PENDING, OperatorGateState.NOT_REQUIRED),
            (OperatorGateState.HELD, OperatorGateState.HELD),
            (OperatorGateState.RELEASED, OperatorGateState.RELEASED),
        ],
    )
    def test_cancel_asks_for_one_release_of_the_bed(
        self, client: TestClient, auth_headers, db_session: Session, said, kept
    ):
        """The print before it was taken off so that this one could start."""
        printer = build_printer(db_session, operator_release_required=True)
        artifact = a_gcode_artifact(db_session, "Two plates")
        now = utcnow()
        first = build_print_job(
            db_session,
            artifact,
            printer=printer,
            state=PrintJobState.COMPLETED,
            started_at=now - timedelta(hours=2),
            finished_at=now - timedelta(hours=1),
            operator_gate_state=said,
        )
        running = build_print_job(
            db_session,
            artifact,
            printer=printer,
            state=PrintJobState.PRINTING,
            source="external",
            started_at=now - timedelta(minutes=5),
        )

        with patch(
            "app.modules.printing.printer_provider.MoonrakerProvider.cancel",
            new_callable=AsyncMock,
            return_value={"result": "ok"},
        ):
            response = client.post(
                f"/api/v1/printers/{printer.id}/cancel", headers=auth_headers
            )

        assert response.status_code == 200, response.text
        db_session.expire_all()
        assert [
            db_session.get_one(PrintJob, job.id).operator_gate_state
            for job in (first, running)
        ] == [kept, OperatorGateState.PENDING]

    def test_set_temperature_builds_gcode(
        self, client: TestClient, auth_headers, db_session: Session
    ):
        p = build_printer(
            db_session, name="Ender 3", moonraker_url="http://10.0.0.1:7125"
        )

        with patch(
            "app.modules.printing.printer_provider.MoonrakerProvider.run_gcode",
            new_callable=AsyncMock,
        ) as mock_gcode:
            mock_gcode.return_value = {"result": "ok"}
            resp = client.post(
                f"/api/v1/printers/{p.id}/temperature",
                json={"heater": "bed", "target": 60},
                headers=auth_headers,
            )
            assert resp.status_code == 200
            mock_gcode.assert_called_once_with("M140 S60")

    def test_emergency_stop_calls_provider(
        self, client: TestClient, auth_headers, db_session: Session
    ):
        p = build_printer(
            db_session, name="Ender 3", moonraker_url="http://10.0.0.1:7125"
        )

        with patch(
            "app.modules.printing.printer_provider.MoonrakerProvider.emergency_stop",
            new_callable=AsyncMock,
        ) as mock_estop:
            mock_estop.return_value = {"result": "ok"}
            resp = client.post(
                f"/api/v1/printers/{p.id}/emergency_stop", headers=auth_headers
            )
            assert resp.status_code == 200
            mock_estop.assert_called_once()

    def test_set_temperature_rejected_for_bambu(
        self, client: TestClient, auth_headers, db_session: Session
    ):
        p = build_printer(
            db_session,
            name="Bambu",
            provider=PrinterProvider.BAMBU_LAN,
            moonraker_url="",
            bambu_host="192.168.1.50",
            bambu_serial="01P00A000000123",
            bambu_access_code="access",
        )

        resp = client.post(
            f"/api/v1/printers/{p.id}/temperature",
            json={"heater": "extruder", "target": 200},
            headers=auth_headers,
        )
        assert resp.status_code == 409

    def test_pause_provider_error_502(
        self, client: TestClient, auth_headers, db_session: Session
    ):
        p = build_printer(
            db_session, name="Ender 3", moonraker_url="http://10.0.0.1:7125"
        )

        with patch(
            "app.modules.printing.printer_provider.MoonrakerProvider.pause",
            new_callable=AsyncMock,
            side_effect=ProviderError("boom", code="printer_offline"),
        ):
            resp = client.post(f"/api/v1/printers/{p.id}/pause", headers=auth_headers)
        assert resp.status_code == 502
        assert resp.json()["detail"] == "printer_offline"

    def test_resume_generic_exception_502(
        self, client: TestClient, auth_headers, db_session: Session
    ):
        p = build_printer(
            db_session, name="Ender 3", moonraker_url="http://10.0.0.1:7125"
        )

        with patch(
            "app.modules.printing.printer_provider.MoonrakerProvider.resume",
            new_callable=AsyncMock,
            side_effect=RuntimeError("secret stack"),
        ):
            resp = client.post(f"/api/v1/printers/{p.id}/resume", headers=auth_headers)
        assert resp.status_code == 502
        assert resp.json()["detail"] == "provider_error"
        assert "secret stack" not in resp.text

    def test_home_404_deleted_printer(
        self, client: TestClient, auth_headers, db_session: Session
    ):
        p = build_printer(
            db_session, "Gone", moonraker_url="http://gone.local", trashed=True
        )
        db_session.refresh(p)

        resp = client.post(
            f"/api/v1/printers/{p.id}/home", json={}, headers=auth_headers
        )
        assert resp.status_code == 404

    def test_temperature_generic_exception_502(
        self, client: TestClient, auth_headers, db_session: Session
    ):
        p = build_printer(
            db_session, name="Ender 3", moonraker_url="http://10.0.0.1:7125"
        )

        with patch(
            "app.modules.printing.printer_provider.MoonrakerProvider.run_gcode",
            new_callable=AsyncMock,
            side_effect=RuntimeError("secret stack"),
        ):
            resp = client.post(
                f"/api/v1/printers/{p.id}/temperature",
                json={"heater": "bed", "target": 50},
                headers=auth_headers,
            )
        assert resp.status_code == 502
        assert resp.json()["detail"] == "provider_error"

    def test_emergency_stop_provider_error_502(
        self, client: TestClient, auth_headers, db_session: Session
    ):
        p = build_printer(
            db_session, name="Ender 3", moonraker_url="http://10.0.0.1:7125"
        )

        with patch(
            "app.modules.printing.printer_provider.MoonrakerProvider.emergency_stop",
            new_callable=AsyncMock,
            side_effect=ProviderError("boom", code="printer_offline"),
        ):
            resp = client.post(
                f"/api/v1/printers/{p.id}/emergency_stop", headers=auth_headers
            )
        assert resp.status_code == 502
        assert resp.json()["detail"] == "printer_offline"

    def test_emergency_stop_generic_exception_502(
        self, client: TestClient, auth_headers, db_session: Session
    ):
        p = build_printer(
            db_session, name="Ender 3", moonraker_url="http://10.0.0.1:7125"
        )

        with patch(
            "app.modules.printing.printer_provider.MoonrakerProvider.emergency_stop",
            new_callable=AsyncMock,
            side_effect=RuntimeError("secret stack"),
        ):
            resp = client.post(
                f"/api/v1/printers/{p.id}/emergency_stop", headers=auth_headers
            )
        assert resp.status_code == 502
        assert resp.json()["detail"] == "provider_error"

    @pytest.mark.parametrize(
        ("path", "body", "method"),
        [
            pytest.param("pause", None, "pause", id="pause"),
            pytest.param("resume", None, "resume", id="resume"),
            pytest.param("cancel", None, "cancel", id="cancel"),
            pytest.param(
                "temperature",
                {"heater": "bed", "target": 50},
                "run_gcode",
                id="temperature",
            ),
            pytest.param("home", {}, "home", id="home"),
            pytest.param("console", {"command": "M105"}, "run_gcode", id="console"),
        ],
    )
    def test_says_another_command_is_still_running(
        self,
        client: TestClient,
        auth_headers,
        db_session: Session,
        path: str,
        body: dict | None,
        method: str,
    ):
        p = build_printer(
            db_session, name="Ender 3", moonraker_url="http://10.0.0.1:7125"
        )

        with patch(
            f"app.modules.printing.printer_provider.MoonrakerProvider.{method}",
            new_callable=AsyncMock,
            side_effect=ProviderError("busy", code=PrintCommandFailure.IN_PROGRESS),
        ):
            resp = client.post(
                f"/api/v1/printers/{p.id}/{path}", json=body, headers=auth_headers
            )

        assert resp.status_code == 409, resp.text
        assert resp.json()["detail"] == "printer_command_in_progress"

    def test_an_unconfirmed_cancel_leaves_the_print_to_the_live_state(
        self, client: TestClient, auth_headers, db_session: Session
    ):
        printer = build_printer(db_session, moonraker_url="http://10.0.0.1:7125")
        job = build_print_job(
            db_session,
            a_gcode_artifact(db_session, "Slow to cancel"),
            printer=printer,
            state=PrintJobState.PRINTING,
        )

        with patch(
            "app.modules.printing.printer_provider.MoonrakerProvider.cancel",
            new_callable=AsyncMock,
            side_effect=ProviderError("?", code=PrintCommandFailure.UNCONFIRMED),
        ):
            resp = client.post(
                f"/api/v1/printers/{printer.id}/cancel", headers=auth_headers
            )

        assert resp.status_code == 502
        assert resp.json()["detail"] == "printer_command_unconfirmed"
        db_session.expire_all()
        assert db_session.get_one(PrintJob, job.id).state is PrintJobState.PRINTING

    def test_a_slow_cancel_spares_the_print_that_began_meanwhile(
        self, client: TestClient, auth_headers, db_session: Session
    ):
        printer = build_printer(db_session, moonraker_url="http://10.0.0.1:7125")
        artifact = a_gcode_artifact(db_session, "Two in a row")
        cancelled = build_print_job(
            db_session, artifact, printer=printer, state=PrintJobState.PRINTING
        )
        following: list[int | None] = []

        async def macro(_provider) -> dict[str, object]:
            job = db_session.get_one(PrintJob, cancelled.id)
            job.state = PrintJobState.CANCELLED
            db_session.add(job)
            db_session.commit()
            following.append(
                build_print_job(
                    db_session, artifact, printer=printer, state=PrintJobState.PRINTING
                ).id
            )
            return {"result": "ok"}

        with patch(
            "app.modules.printing.printer_provider.MoonrakerProvider.cancel", macro
        ):
            resp = client.post(
                f"/api/v1/printers/{printer.id}/cancel", headers=auth_headers
            )

        assert resp.status_code == 200, resp.text
        db_session.expire_all()
        assert (
            db_session.get_one(PrintJob, following[0]).state is PrintJobState.PRINTING
        )

    def test_holds_no_database_transaction_while_the_macro_runs(
        self, app: FastAPI, client: TestClient, auth_headers, db_session: Session
    ):
        printer = build_printer(db_session, moonraker_url="http://10.0.0.1:7125")
        request_sessions: list[Session] = []
        held: list[bool] = []

        def tracked() -> Iterator[Session]:
            with get_session_factory().scoped_session() as session:
                request_sessions.append(session)
                yield session

        async def macro(_provider) -> dict[str, object]:
            held.extend(session.in_transaction() for session in request_sessions)
            return {"result": "ok"}

        with (
            patch.dict(app.dependency_overrides, {get_session: tracked}),
            patch(
                "app.modules.printing.printer_provider.MoonrakerProvider.resume", macro
            ),
        ):
            resp = client.post(
                f"/api/v1/printers/{printer.id}/resume", headers=auth_headers
            )

        assert resp.status_code == 200, resp.text
        assert held == [False]

    def test_refuses_an_action_the_provider_cannot_perform(
        self, client: TestClient, auth_headers, db_session: Session
    ):
        from dataclasses import replace

        from app.modules.printing.printer_provider import MoonrakerProvider

        p = build_printer(
            db_session, name="No pause", moonraker_url="http://10.0.0.9:7125"
        )
        no_pause = replace(MoonrakerProvider.capabilities, supported=frozenset())

        with patch.object(MoonrakerProvider, "capabilities", no_pause):
            response = client.post(
                f"/api/v1/printers/{p.id}/pause", headers=auth_headers
            )

        # 409, not 502: the machine is fine, it simply cannot do this.
        assert response.status_code == 409, response.text
        assert response.json()["detail"] == "operation_not_supported_for_provider"

    def test_refuses_a_gcode_action_for_a_printer_that_was_deleted(
        self, client: TestClient, auth_headers, db_session: Session
    ):
        from app.core.time import utcnow

        p = build_printer(
            db_session, name="Deleted", moonraker_url="http://10.0.0.8:7125"
        )
        p.deleted_at = utcnow()
        db_session.add(p)
        db_session.commit()

        response = client.post(
            f"/api/v1/printers/{p.id}/home", headers=auth_headers, json={"axes": ""}
        )

        assert response.status_code == 404, response.text
        assert response.json()["detail"] == "printer_not_found"
