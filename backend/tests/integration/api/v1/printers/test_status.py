"""What a printer is doing right now, and what it has done.

Status is the most-polled surface in the app — every dashboard card refreshes it — so its
failure modes are about *degradation*, not correctness. A printer that cannot be reached
must produce a row that says so, not an error that blanks the dashboard, and a diagnostics
call must report the specific reason (no address, wrong credentials, unreachable) rather
than a generic failure an operator cannot act on.
"""

from __future__ import annotations

import asyncio
import socket
from datetime import timedelta
from unittest.mock import AsyncMock, patch

import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session, select

from app.api.v1.printers import farm_dashboard
from app.core.time import utcnow
from app.db.models import (
    CollectionRole,
    FileType,
    PrinterRole,
    PrinterStatus,
    PrintJobState,
    User,
)
from app.db.stored_ids import stored_id
from app.modules.printing import printer_address
from app.modules.printing.printer_provider import ProviderError
from tests._statements import StatementLog
from tests.factories import (
    a_gcode_artifact,
    bearer,
    build_collection,
    build_file,
    build_model,
    build_print_job,
    build_printer,
    build_user,
    grant_collection_role,
    grant_printer_role,
    printer_config,
)
from tests.factories.print_history_scale import build_print_history_at_scale
from tests.fakes.printer_hub import build_hub
from tests.fakes.sqlite_work import sqlite_work
from tests.integration.api.v1.printers._helpers import user_headers


class TestPrinterStatus:
    def test_status_returns_the_printer_with_its_snapshot(
        self, client: TestClient, auth_headers, db_session: Session
    ):
        p = build_printer(
            db_session, name="Ender 3", moonraker_url="http://10.0.0.1:7125"
        )

        resp = client.get(f"/api/v1/printers/{p.id}/status", headers=auth_headers)
        assert resp.status_code == 200
        data = resp.json()
        assert data["printer"]["name"] == "Ender 3"
        assert data["snapshot"] == {}

    def test_status_404(self, client: TestClient, auth_headers):
        resp = client.get("/api/v1/printers/99999/status", headers=auth_headers)
        assert resp.status_code == 404


class TestPrinterJobs:
    def test_jobs_empty(self, client: TestClient, auth_headers, db_session: Session):
        p = build_printer(
            db_session, name="Ender 3", moonraker_url="http://10.0.0.1:7125"
        )

        resp = client.get(f"/api/v1/printers/{p.id}/jobs", headers=auth_headers)
        assert resp.status_code == 200
        assert resp.json() == []

    def test_jobs_lists_in_order(
        self, client: TestClient, auth_headers, db_session: Session
    ):

        m = build_model(db_session, name="Model", slug="model", hash="i" * 64)

        f = build_file(
            db_session,
            m,
            path="/data/model.gcode",
            filename="model.gcode",
            file_type="gcode",
            version=1,
            size_bytes=100,
            sha256="j" * 64,
        )

        p = build_printer(
            db_session, name="Ender 3", moonraker_url="http://10.0.0.1:7125"
        )

        build_print_job(
            db_session,
            f,
            printer_id=p.id,
            remote_filename="model.gcode",
            state=PrintJobState.COMPLETED,
            progress=1.0,
        )

        resp = client.get(f"/api/v1/printers/{p.id}/jobs", headers=auth_headers)
        assert resp.status_code == 200
        data = resp.json()
        assert len(data) == 1
        assert data[0]["state"] == "completed"
        assert data[0]["remote_filename"] == "model.gcode"

    @pytest.mark.parametrize("path", ["/printers/{id}/jobs", "/fleet/queue"])
    @pytest.mark.parametrize(
        "printed",
        [pytest.param(False, id="only-sent"), pytest.param(True, id="started")],
    )
    def test_a_finished_job_says_whether_it_printed(
        self,
        client: TestClient,
        auth_headers,
        db_session: Session,
        path: str,
        printed: bool,
    ) -> None:
        """A sent file ends as completed too, and must not read as a print."""
        model = build_model(db_session, name="Model", slug="model", hash="c" * 64)
        file = build_file(db_session, model, filename="cube.gcode", file_type="gcode")
        printer = build_printer(db_session, name="X1")
        build_print_job(
            db_session,
            file,
            printer=printer,
            state=PrintJobState.COMPLETED,
            start_requested_at=None,
            started_at=utcnow() if printed else None,
        )

        resp = client.get(f"/api/v1{path.format(id=printer.id)}", headers=auth_headers)

        assert [job["is_print"] for job in resp.json()] == [printed]

    @pytest.mark.parametrize("path", ["/printers/{id}/jobs", "/fleet/queue"])
    def test_unclassified_capture_failure_is_reported_by_its_code(
        self, client: TestClient, auth_headers, db_session: Session, path: str
    ) -> None:
        """These reads are compressed, so an exception's own text stays out of them.

        A storage or transport library decides what its message quotes, and a
        secret in a compressed response can be guessed from its size.
        """
        model = build_model(db_session, name="Model", slug="model", hash="c" * 64)
        file = build_file(db_session, model, filename="cube.gcode", file_type="gcode")
        printer = build_printer(db_session, name="X1")
        build_print_job(
            db_session,
            file,
            printer=printer,
            source="external",
            artifact_evidence="capture_failed",
            artifact_capture_error="artifact_capture_failed",
            artifact_capture_error_code="artifact_capture_failed",
            artifact_capture_error_message="PUT https://u:hunter2@nas.test failed",
        )

        resp = client.get(f"/api/v1{path.format(id=printer.id)}", headers=auth_headers)

        assert resp.status_code == 200
        (job,) = resp.json()
        assert job["reproducibility"]["error"] == {
            "code": "artifact_capture_failed",
            "message": "artifact_capture_failed",
        }
        assert "hunter2" not in resp.text

    def test_non_superuser_cannot_list_jobs(
        self, client: TestClient, db_session: Session
    ):
        headers = user_headers(db_session, "job-viewer")
        viewer = db_session.exec(
            select(User).where(User.username == "job-viewer")
        ).one()
        allowed = build_collection(
            db_session, name="Allowed", slug="allowed", path="allowed"
        )
        denied = build_collection(
            db_session, name="Denied", slug="denied", path="denied"
        )
        db_session.add_all([allowed, denied])
        db_session.commit()
        db_session.refresh(allowed)
        db_session.refresh(denied)
        grant_collection_role(db_session, viewer, allowed, CollectionRole.VIEW)
        allowed_model = build_model(
            db_session,
            name="Allowed job model",
            slug="allowed-job-model",
            hash="7" * 64,
            collection_id=allowed.id,
        )
        denied_model = build_model(
            db_session,
            name="Denied job model",
            slug="denied-job-model",
            hash="8" * 64,
            collection_id=denied.id,
        )
        printer = build_printer(
            db_session, name="Ender 3", moonraker_url="http://10.0.0.1:7125"
        )
        db_session.add_all([allowed_model, denied_model, printer])
        db_session.commit()
        db_session.refresh(allowed_model)
        db_session.refresh(denied_model)
        allowed_file = build_file(
            db_session,
            allowed_model,
            path="/data/allowed-job.gcode",
            filename="allowed-job.gcode",
            file_type=FileType.GCODE,
            size_bytes=100,
            sha256="9" * 64,
        )
        denied_file = build_file(
            db_session,
            denied_model,
            path="/data/denied-job.gcode",
            filename="denied-job.gcode",
            file_type=FileType.GCODE,
            version=1,
            size_bytes=100,
            sha256="a" * 64,
        )
        db_session.add_all([allowed_file, denied_file])
        db_session.commit()
        db_session.refresh(allowed_file)
        db_session.refresh(denied_file)
        db_session.refresh(printer)
        build_print_job(
            db_session,
            allowed_file,
            printer=printer,
            remote_filename="allowed.gcode",
            state=PrintJobState.COMPLETED,
        )
        build_print_job(
            db_session,
            denied_file,
            printer=printer,
            remote_filename="denied.gcode",
            state=PrintJobState.COMPLETED,
        )

        resp = client.get(f"/api/v1/printers/{printer.id}/jobs", headers=headers)

        assert resp.status_code == 403
        assert resp.json()["detail"] == "printer_permission_denied"


class TestDashboard:
    def test_counts_only_visible_active_jobs_without_loading_history(
        self, client: TestClient, db_session: Session, sql_statements: StatementLog
    ) -> None:
        viewer = build_user(db_session, "dashboard-viewer")
        visible = build_printer(db_session, "Visible")
        private = build_printer(db_session, "Private")
        grant_printer_role(db_session, viewer, visible, PrinterRole.VIEW)
        file = a_gcode_artifact(db_session, "Cube")
        survivor = build_print_job(db_session, file, printer=visible)
        for state in (
            PrintJobState.UPLOADING,
            PrintJobState.STARTED,
            PrintJobState.PRINTING,
            PrintJobState.PAUSED,
            PrintJobState.COMPLETED,
        ):
            build_print_job(db_session, file, printer=visible, state=state)
        build_print_job(db_session, file, printer=private)
        build_print_job(db_session, file, printer=visible, deleted_at=utcnow())
        build_print_job(
            db_session,
            file,
            printer=visible,
            dedupe_absorbed_at=utcnow(),
            dedupe_survivor_id=survivor.id,
        )
        headers = bearer(viewer)

        with sql_statements.recording():
            response = client.get("/api/v1/printers/dashboard", headers=headers)

        assert response.status_code == 200
        assert response.json()["total_printers"] == 1
        assert response.json()["active_jobs"] == 5
        jobs = [
            s.sql.lower()
            for s in sql_statements.statements
            if "FROM print_jobs" in s.sql
        ]
        assert len(jobs) == 1
        assert jobs[0].startswith("select count(")

    @pytest.mark.usefixtures("no_planner_statistics")
    @pytest.mark.parametrize("analyzed", [False, True])
    def test_dashboard_work_stays_flat_as_history_grows(
        self, db_session: Session, analyzed: bool
    ) -> None:
        admin = build_user(db_session, "dashboard-admin", superuser=True)
        printer = build_printer(db_session, "Dashboard")
        file = a_gcode_artifact(db_session, "Live")
        build_print_job(db_session, file, printer=printer)

        def work_for_history(name: str, prints: int) -> int:
            model = build_model(db_session, name)
            build_print_history_at_scale(
                db_session,
                model_ids=[stored_id(model)],
                printer_ids=[stored_id(printer)],
                prints=prints,
                start=utcnow() - timedelta(days=1),
                spacing=timedelta(seconds=1),
            )
            if analyzed:
                db_session.connection().exec_driver_sql("ANALYZE")
                db_session.commit()
            db_session.expire_all()
            with sqlite_work(db_session) as work:
                dashboard = farm_dashboard(admin, db_session)
            assert dashboard["active_jobs"] == 1
            return work.instructions

        small = work_for_history("Initial", 20)
        large = work_for_history("Completed", 2000)
        assert large - small < 2000

    def test_dashboard_empty(self, client: TestClient, auth_headers):
        resp = client.get("/api/v1/printers/dashboard", headers=auth_headers)
        assert resp.status_code == 200
        data = resp.json()
        assert data["total_printers"] == 0
        assert data["status_counts"] == {}
        assert data["active_jobs"] == 0
        assert data["groups"] == []

    def test_dashboard_with_printers(
        self, client: TestClient, auth_headers, db_session: Session
    ):
        # All three start UNKNOWN: this test counts what the *hub* reports, so a
        # printer nobody has polled must not already be counted as ready.
        p1 = build_printer(
            db_session,
            name="P1",
            moonraker_url="http://10.0.0.1:7125",
            group="garage",
            status=PrinterStatus.UNKNOWN,
        )
        p2 = build_printer(
            db_session,
            name="P2",
            moonraker_url="http://10.0.0.2:7125",
            group="garage",
            status=PrinterStatus.UNKNOWN,
        )
        build_printer(
            db_session,
            name="P3",
            moonraker_url="http://10.0.0.3:7125",
            status=PrinterStatus.UNKNOWN,
        )

        hub = build_hub()
        asyncio.run(hub._mark_status(p1.id, status="printing", error=None))
        asyncio.run(hub._mark_status(p2.id, status="ready", error=None))

        resp = client.get("/api/v1/printers/dashboard", headers=auth_headers)
        assert resp.status_code == 200
        data = resp.json()
        assert data["total_printers"] == 3
        assert data["status_counts"].get("printing") == 1
        assert data["status_counts"].get("ready") == 1
        assert data["status_counts"].get("unknown") == 1
        groups = {g["name"]: g["count"] for g in data["groups"]}
        assert groups.get("garage") == 2
        assert groups.get("__ungrouped") == 1


class TestPrinterDiagnostics:
    def test_diagnostics_404_deleted_printer(
        self, client: TestClient, auth_headers, db_session: Session
    ):

        p = printer_config("Gone", moonraker_url="http://gone.local")
        p.deleted_at = utcnow()
        db_session.add(p)
        db_session.commit()
        db_session.refresh(p)

        resp = client.get(f"/api/v1/printers/{p.id}/diagnostics", headers=auth_headers)
        assert resp.status_code == 404
        assert resp.json()["detail"] == "printer_not_found"

    def test_diagnostics_configuration_error(
        self, client: TestClient, auth_headers, db_session: Session
    ):
        # Direct DB insert bypasses the API's own _validate_provider_config,
        # simulating a row whose provider build() itself fails.
        p = build_printer(
            db_session,
            name="Bad Elegoo",
            provider="elegoo_centauri",
            moonraker_url="",
            provider_variant="generic",
            elegoo_centauri_host="1.2.3.4",
        )

        resp = client.get(f"/api/v1/printers/{p.id}/diagnostics", headers=auth_headers)
        assert resp.status_code == 200
        body = resp.json()
        assert body["ok"] is False
        config_check = next(c for c in body["checks"] if c["name"] == "configuration")
        assert config_check["ok"] is False
        assert config_check["code"] == "provider_credentials_missing"

    def test_diagnostics_provider_error_check(
        self, client: TestClient, auth_headers, db_session: Session
    ):
        p = build_printer(
            db_session, name="Ender 3", moonraker_url="http://10.0.0.1:7125"
        )

        offline = ProviderError("boom", code="printer_offline")
        # Diagnostics runs provider_info *and* live_status; both talk to the printer, so
        # both are stood in for. Leaving query_status real made the endpoint dial
        # 10.0.0.1:7125 for the seconds it took to time out.
        with (
            patch(
                "app.modules.printing.printer_provider.MoonrakerProvider.info",
                new_callable=AsyncMock,
                side_effect=offline,
            ),
            patch(
                "app.modules.printing.printer_provider.MoonrakerProvider.query_status",
                new_callable=AsyncMock,
                side_effect=offline,
            ),
        ):
            resp = client.get(
                f"/api/v1/printers/{p.id}/diagnostics", headers=auth_headers
            )
        assert resp.status_code == 200
        body = resp.json()
        assert body["ok"] is False
        info_check = next(c for c in body["checks"] if c["name"] == "provider_info")
        assert info_check["ok"] is False
        assert info_check["code"] == "printer_offline"

    def test_diagnostics_names_an_unresolved_local_address(
        self, client: TestClient, auth_headers, db_session: Session, monkeypatch
    ):
        p = build_printer(db_session, name="MK4", moonraker_url="http://mk4.local:7125")

        async def unresolvable(host: str) -> object:
            raise socket.gaierror(socket.EAI_NONAME, "Name or service not known")

        monkeypatch.setattr(printer_address, "_system_resolve", unresolvable)

        resp = client.get(f"/api/v1/printers/{p.id}/diagnostics", headers=auth_headers)

        assert resp.status_code == 200
        body = resp.json()
        assert body["ok"] is False
        address = next(c for c in body["checks"] if c["name"] == "address")
        assert address == {
            "name": "address",
            "ok": False,
            "code": "printer_mdns_host_unresolved",
            "detail": "mk4.local",
        }

    def test_diagnostics_skips_the_printer_after_an_address_failure(
        self, client: TestClient, auth_headers, db_session: Session, monkeypatch
    ):
        p = build_printer(
            db_session, name="Voron", moonraker_url="http://voron.lan:7125"
        )

        async def unresolvable(host: str) -> object:
            raise socket.gaierror(socket.EAI_NONAME, "Name or service not known")

        monkeypatch.setattr(printer_address, "_system_resolve", unresolvable)

        with patch(
            "app.modules.printing.printer_provider.MoonrakerProvider.info",
            new_callable=AsyncMock,
        ) as info:
            resp = client.get(
                f"/api/v1/printers/{p.id}/diagnostics", headers=auth_headers
            )

        assert [c["name"] for c in resp.json()["checks"]] == [
            "configuration",
            "address",
        ]
        info.assert_not_awaited()

    def test_reports_a_printer_that_was_deleted(
        self, client: TestClient, auth_headers, db_session: Session
    ) -> None:

        printer = build_printer(
            db_session, name="Gone", moonraker_url="http://gone.local:7125"
        )
        printer.deleted_at = utcnow()
        db_session.add(printer)
        db_session.commit()

        response = client.get(
            f"/api/v1/printers/{printer.id}/diagnostics", headers=auth_headers
        )

        assert response.status_code == 404, response.text
        assert response.json()["detail"] == "printer_not_found"


class TestStoredSnapshot:
    def test_reconfiguration_hides_old_frames(self, client, auth_headers, db_session):
        from tests.factories.printers import record_observation

        printer = build_printer(db_session)
        path = f"/api/v1/printers/{printer.id}/status"
        frame = {"extruder": {"temperature": 42}}
        record_observation(db_session, printer, frame)
        assert client.get(path, headers=auth_headers).json()["snapshot"] == frame
        printer.edit_version += 1
        db_session.commit()
        assert client.get(path, headers=auth_headers).json()["snapshot"] == {}

    def test_abandoned_connection_expires(self, client, auth_headers, db_session):
        from datetime import timedelta

        from tests.factories.printers import record_observation

        printer = build_printer(db_session)
        record_observation(
            db_session,
            printer,
            {"fan": {"speed": 0.9}},
            received=utcnow() - timedelta(minutes=3),
        )
        path = f"/api/v1/printers/{printer.id}/status"
        assert client.get(path, headers=auth_headers).json()["snapshot"] == {}
