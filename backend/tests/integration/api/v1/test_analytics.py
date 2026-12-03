"""Projected analytics follows the existing statistics authorization boundary."""

from pydantic import SecretStr

from app.core.config import _overlay
from app.db.models import FileType, JobKind
from app.modules.work import nudge

_PATH = "/api/v1/analytics/prints/monthly"


class TestMonthlyAnalytics:
    def test_requires_an_administrator(self, client, user_headers):
        assert (
            client.get(_PATH, headers=user_headers("analytics-member")).status_code
            == 403
        )

    def test_reports_disabled_without_reading_transactional_statistics(
        self, client, auth_headers
    ):
        response = client.get(_PATH, headers=auth_headers)

        assert response.json() == {"status": "unavailable", "reason": "disabled"}

    def test_reads_the_projected_revision(
        self,
        client,
        auth_headers,
        db_session,
        make_model,
        make_file,
        make_printer,
        monkeypatch,
        tmp_path,
        work_engine,
    ):
        monkeypatch.setitem(_overlay, "data_root", tmp_path)
        monkeypatch.setitem(
            _overlay, "analytics_url", SecretStr("duckdb:///analytics/prints.duckdb")
        )
        model = make_model()
        file = make_file(model, file_type=FileType.GCODE)
        printer = make_printer()
        nudge(JobKind.ANALYTICS_PROJECT)
        work_engine.drain()

        creation = client.post(
            f"/api/v1/models/{model.id}/print-jobs",
            headers=auth_headers,
            json={"file_id": file.id, "printer_id": printer.id, "state": "completed"},
        )
        assert creation.status_code == 200, creation.text
        token = creation.headers["X-PrintStash-Analytics-Revision"]
        stale = client.get(_PATH, params={"fresh": token}, headers=auth_headers)
        work_engine.drain()
        fresh = client.get(_PATH, params={"fresh": token}, headers=auth_headers)

        assert stale.json()["stale"] is True
        assert stale.json()["rows"] == []
        assert fresh.json()["stale"] is False
        assert fresh.json()["pending_changes"] == 0
        [row] = fresh.json()["rows"]
        assert row["completed"] == 1
        assert row["printer_id"] == printer.id


class TestPrinterTemperatureSeries:
    def test_requires_printer_access(self, client, user_headers, make_printer):
        printer = make_printer()

        response = client.get(
            f"/api/v1/analytics/printers/{printer.id}/temperatures",
            params={
                "start_at": "2026-01-01T00:00:00Z",
                "end_at": "2026-01-01T00:15:00Z",
            },
            headers=user_headers("unassigned-member"),
        )

        assert response.status_code == 403
