"""Projected analytics follows the existing statistics authorization boundary."""

from datetime import UTC, datetime, timedelta

import pytest
from pydantic import SecretStr

from app.core.config import ProcessRole, _overlay
from app.core.telemetry_sampling import TelemetryInterval
from app.core.time import utcnow
from app.db.models import FileType, JobKind, PrintJobState
from app.modules.analytics import reads
from app.modules.analytics.telemetry import (
    TelemetryPrinterState,
    TelemetrySample,
    append_duckdb,
)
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

    @pytest.mark.parametrize(
        ("url", "role", "reason"),
        [
            (
                "clickhouse://legacy.invalid/printstash",
                ProcessRole.ALL,
                "legacy_configuration",
            ),
            ("duckdb:///analytics.duckdb", ProcessRole.API, "unsupported_topology"),
        ],
    )
    def test_reports_the_inactive_projection(
        self, client, auth_headers, monkeypatch, url, role, reason
    ):
        monkeypatch.setitem(_overlay, "analytics_url", SecretStr(url))
        monkeypatch.setitem(_overlay, "process_role", role)

        response = client.get(_PATH, headers=auth_headers)

        assert response.json() == {"status": "unavailable", "reason": reason}

    def test_reports_rebuilding_before_the_first_projection(
        self, client, auth_headers, monkeypatch, tmp_path
    ):
        monkeypatch.setitem(_overlay, "data_root", tmp_path)
        monkeypatch.setitem(
            _overlay, "analytics_url", SecretStr("duckdb:///analytics.duckdb")
        )

        response = client.get(_PATH, headers=auth_headers)

        assert response.json() == {"status": "unavailable", "reason": "rebuilding"}

    def test_reports_a_missing_projection_table_as_unavailable(
        self, client, auth_headers, monkeypatch, tmp_path, work_engine
    ):
        from app.modules.analytics.duckdb_projection import connect

        monkeypatch.setitem(_overlay, "data_root", tmp_path)
        monkeypatch.setitem(
            _overlay, "analytics_url", SecretStr("duckdb:///analytics.duckdb")
        )
        nudge(JobKind.ANALYTICS_PROJECT)
        work_engine.drain()
        with connect(tmp_path / "analytics.duckdb") as engine:
            engine.execute("DROP TABLE print_job_monthly")
            engine.execute("DROP TABLE print_job")

        response = client.get(_PATH, headers=auth_headers)

        assert response.json() == {
            "status": "unavailable",
            "reason": "engine_unavailable",
        }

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

        read = reads._monthly_rows
        queries = []

        def observe(*args):
            queries.append(args)
            return read(*args)

        monkeypatch.setattr(reads, "_monthly_rows", observe)
        client.get(_PATH, headers=auth_headers).raise_for_status()
        client.get(_PATH, headers=auth_headers).raise_for_status()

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

        assert len(queries) == 2
        assert stale.json()["stale"] is True
        assert stale.json()["rows"] == []
        assert fresh.json()["stale"] is False
        assert fresh.json()["pending_changes"] == 0
        [row] = fresh.json()["rows"]
        assert row["completed"] == 1
        assert row["printer_id"] == printer.id


class TestPrinterTemperatureSeries:
    @pytest.mark.parametrize("end_at", ["2026-01-01T00:00:00Z", "2025-12-31T23:59:59Z"])
    def test_rejects_an_empty_or_reversed_range(
        self, client, auth_headers, make_printer, end_at
    ):
        printer = make_printer()

        response = client.get(
            f"/api/v1/analytics/printers/{printer.id}/temperatures",
            params={"start_at": "2026-01-01T00:00:00Z", "end_at": end_at},
            headers=auth_headers,
        )

        assert response.status_code == 422
        assert response.json()["detail"] == "invalid_telemetry_range"

    def test_reports_when_temperature_analytics_is_disabled(
        self, client, auth_headers, make_printer
    ):
        printer = make_printer()

        response = client.get(
            f"/api/v1/analytics/printers/{printer.id}/temperatures",
            params={
                "start_at": "2026-01-01T00:00:00Z",
                "end_at": "2026-01-01T00:15:00Z",
            },
            headers=auth_headers,
        )

        assert response.json() == {"status": "unavailable", "reason": "disabled"}

    def test_reports_unavailable_telemetry_in_a_split_deployment(
        self, client, auth_headers, make_printer, monkeypatch
    ):
        printer = make_printer()
        monkeypatch.setitem(
            _overlay, "analytics_url", SecretStr("duckdb:///analytics.duckdb")
        )
        monkeypatch.setitem(_overlay, "process_role", ProcessRole.API)

        response = client.get(
            f"/api/v1/analytics/printers/{printer.id}/temperatures",
            params={
                "start_at": "2026-01-01T00:00:00Z",
                "end_at": "2026-01-01T00:15:00Z",
            },
            headers=auth_headers,
        )

        assert response.json() == {
            "status": "unavailable",
            "reason": "unsupported_topology",
        }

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


class TestTelemetrySampling:
    path = "/api/v1/analytics/telemetry/sampling"

    def test_denies_nonadministrators(self, client, user_headers):
        assert client.get(self.path, headers=user_headers("member")).status_code == 403

    def test_reads_the_deployment_default_before_anyone_chooses(
        self, client, auth_headers, monkeypatch
    ):
        monkeypatch.setitem(_overlay, "analytics_telemetry_enabled", True)

        body = client.get(self.path, headers=auth_headers).json()

        assert (body["enabled"], body["interval"]) == (True, "30s")

    def test_saves_the_administrators_choice(self, client, auth_headers):
        response = client.put(
            self.path, headers=auth_headers, json={"enabled": True, "interval": "60s"}
        )

        assert response.status_code == 200, response.text
        saved = client.get(self.path, headers=auth_headers).json()
        assert (saved["enabled"], saved["interval"], saved["source"]) == (
            True,
            "60s",
            "settings",
        )

    def test_a_saved_choice_wins_over_the_environment(
        self, client, auth_headers, monkeypatch
    ):
        monkeypatch.setitem(_overlay, "analytics_telemetry_enabled", True)
        client.put(
            self.path, headers=auth_headers, json={"enabled": False, "interval": "15s"}
        )

        body = client.get(self.path, headers=auth_headers).json()

        assert (body["enabled"], body["interval"]) == (False, "15s")

    def test_refuses_an_interval_outside_the_choices(self, client, auth_headers):
        response = client.put(
            self.path, headers=auth_headers, json={"enabled": True, "interval": "10s"}
        )

        assert response.status_code == 422


class TestTelemetryRetention:
    path = "/api/v1/analytics/telemetry/retention"

    def test_denies_nonadministrators(self, client, user_headers):
        assert client.get(self.path, headers=user_headers("member")).status_code == 403

    def test_requires_confirmation_to_shorten_retention(self, client, auth_headers):
        current = client.get(self.path, headers=auth_headers).json()

        response = client.put(
            self.path,
            headers=auth_headers,
            json={"selection": {"mode": "days", "days": 30}, "expected": current},
        )

        assert response.status_code == 422
        assert response.json()["detail"] == "telemetry_retention_confirmation_required"

    def test_restores_the_environment_setting_after_clearing_override(
        self, client, auth_headers, monkeypatch
    ):
        monkeypatch.setitem(_overlay, "analytics_telemetry_retention", "120d")
        current = client.get(self.path, headers=auth_headers).json()
        changed = client.put(
            self.path,
            headers=auth_headers,
            json={"selection": {"mode": "forever"}, "expected": current},
        ).json()

        result = client.put(
            self.path,
            headers=auth_headers,
            json={
                "selection": {"mode": "inherit"},
                "expected": changed,
                "confirm_reduction": True,
            },
        ).json()

        assert result["source"] == "environment"
        assert result["effective"] == {"mode": "days", "days": 120}

    def test_rejects_an_edit_of_an_outdated_policy(self, client, auth_headers):
        prior = client.get(self.path, headers=auth_headers).json()
        assert (
            client.put(
                self.path,
                headers=auth_headers,
                json={"selection": {"mode": "forever"}, "expected": prior},
            ).status_code
            == 200
        )

        result = client.put(
            self.path,
            headers=auth_headers,
            json={
                "selection": {"mode": "days", "days": 45},
                "expected": prior,
                "confirm_reduction": True,
            },
        )

        assert result.status_code == 409


class TestPrinterSeries:
    path = "/api/v1/analytics/series"
    params = {
        "from": "2026-03-01T00:00:00Z",
        "to": "2026-03-01T00:01:00Z",
        "series": "nozzle",
    }

    def test_requires_authentication(self, client, make_printer):
        printer = make_printer()

        response = client.get(
            self.path, params={**self.params, "printer_id": printer.id}
        )

        assert response.status_code == 401

    def test_reports_disabled_analytics(self, client, auth_headers, make_printer):
        printer = make_printer()

        response = client.get(
            self.path,
            params={**self.params, "printer_id": printer.id},
            headers=auth_headers,
        )

        assert response.json() == {"status": "unavailable", "reason": "disabled"}

    def test_requires_printer_access(self, client, user_headers, make_printer):
        printer = make_printer()

        response = client.get(
            self.path,
            params={**self.params, "printer_id": printer.id},
            headers=user_headers("unassigned-series-member"),
        )

        assert response.status_code == 403

    @pytest.mark.parametrize(
        ("params", "detail"),
        [
            pytest.param({"step": "5s"}, "30–2000 points", id="manual-limit"),
            pytest.param(
                {"series": "nozzle,unknown"},
                "Unknown telemetry series",
                id="unknown-series",
            ),
            pytest.param(
                {"series": "nozzle,nozzle"},
                "Duplicate telemetry series",
                id="duplicate-series",
            ),
            pytest.param(
                {"tz": "Unknown/Zone"}, "Unknown IANA timezone", id="timezone"
            ),
            pytest.param(
                {"since": "2026-03-01T00:00:00"},
                "cursor must include a timezone",
                id="naive-cursor",
            ),
            pytest.param(
                {"since": "0001-01-01T00:00:00+05:00"},
                "cursor is outside the supported calendar",
                id="cursor-utc-underflow",
            ),
        ],
    )
    def test_rejects_invalid_series_queries(
        self, client, auth_headers, make_printer, params, detail
    ):
        printer = make_printer()

        response = client.get(
            self.path,
            params={**self.params, "printer_id": printer.id, **params},
            headers=auth_headers,
        )

        assert response.status_code == 422, response.text
        assert detail in response.json()["detail"]


class TestPrintJobSeries:
    path = "/api/v1/analytics/series"

    @pytest.fixture
    def completed_print(self, make_model, make_file, make_printer, make_print_job):
        printer = make_printer()
        job = make_print_job(
            make_file(make_model()),
            printer=printer,
            state=PrintJobState.COMPLETED,
            started_at=datetime(2026, 3, 1, 12, 0),
            finished_at=datetime(2026, 3, 1, 12, 10),
        )
        return job

    def test_includes_the_warmup_before_a_completed_print(
        self, client, auth_headers, completed_print, monkeypatch, tmp_path
    ):
        monkeypatch.setitem(_overlay, "data_root", tmp_path)
        monkeypatch.setitem(
            _overlay, "analytics_url", SecretStr("duckdb:///analytics.duckdb")
        )
        append_duckdb(
            tmp_path / "analytics.duckdb",
            [],
            None,
            interval=TelemetryInterval.SECONDS_5,
        )

        response = client.get(
            self.path,
            params={"job_id": completed_print.id, "series": "nozzle"},
            headers=auth_headers,
        )

        assert response.status_code == 200, response.text
        result = response.json()
        assert (result["from"], result["to"]) == (
            "2026-03-01T11:55:00Z",
            "2026-03-01T12:10:00Z",
        )

    def test_resolves_an_active_print_through_the_present(
        self,
        client,
        auth_headers,
        make_model,
        make_file,
        make_printer,
        make_print_job,
        monkeypatch,
        tmp_path,
    ):
        monkeypatch.setitem(_overlay, "data_root", tmp_path)
        monkeypatch.setitem(
            _overlay, "analytics_url", SecretStr("duckdb:///analytics.duckdb")
        )
        append_duckdb(
            tmp_path / "analytics.duckdb",
            [],
            None,
            interval=TelemetryInterval.SECONDS_5,
        )
        requested_at = datetime.now(UTC)
        job = make_print_job(
            make_file(make_model()),
            printer=make_printer(),
            state=PrintJobState.PRINTING,
            started_at=(requested_at - timedelta(seconds=15)).replace(tzinfo=None),
        )

        response = client.get(
            self.path,
            params={"job_id": job.id, "series": "nozzle"},
            headers=auth_headers,
        )

        assert response.status_code == 200, response.text
        assert (
            requested_at
            <= datetime.fromisoformat(response.json()["to"])
            <= datetime.now(UTC)
        )

    def test_rejects_prints_outside_the_printer_scope(
        self, client, user_headers, completed_print
    ):
        response = client.get(
            self.path,
            params={"job_id": completed_print.id, "series": "nozzle"},
            headers=user_headers("unassigned-print-series-member"),
        )

        assert response.status_code == 403

    def test_rejects_a_mismatched_printer(
        self, client, auth_headers, completed_print, make_printer
    ):
        response = client.get(
            self.path,
            params={
                "job_id": completed_print.id,
                "printer_id": make_printer().id,
                "series": "nozzle",
            },
            headers=auth_headers,
        )

        assert response.status_code == 404

    def test_rejects_explicit_bounds_combined_with_a_job(
        self, client, auth_headers, completed_print
    ):
        response = client.get(
            self.path,
            params={
                "job_id": completed_print.id,
                "from": "2026-03-01T12:00:00Z",
                "series": "nozzle",
            },
            headers=auth_headers,
        )

        assert response.status_code == 422
        assert response.json()["detail"] == "Use job_id or explicit time bounds"

    def test_rejects_a_print_that_has_not_started(
        self, client, auth_headers, make_model, make_file, make_printer, make_print_job
    ):
        job = make_print_job(make_file(make_model()), printer=make_printer())

        response = client.get(
            self.path,
            params={"job_id": job.id, "series": "nozzle"},
            headers=auth_headers,
        )

        assert response.status_code == 422, response.text


class TestMetricReferences:
    """The projection has wider integers than the rows it copies."""

    @pytest.mark.parametrize(
        "path",
        [
            "/api/v1/analytics/metrics/print_outcomes",
            "/api/v1/analytics/metrics/print_outcomes/series",
        ],
    )
    @pytest.mark.parametrize("reference", [2**63, 2**200])
    def test_refuses_an_id_no_row_can_have(self, client, auth_headers, path, reference):
        response = client.get(
            path, params={"printer_id": reference}, headers=auth_headers
        )

        assert response.status_code == 422
        assert response.json()["detail"] == "Filter ids must fit a 64-bit integer"


class TestFleetMetrics:
    """The fleet panels answer every range the Statistics page offers."""

    @pytest.fixture
    def serviced(
        self,
        db_session,
        make_printer,
        make_printer_maintenance_log,
        monkeypatch,
        tmp_path,
        work_engine,
    ):
        monkeypatch.setitem(_overlay, "data_root", tmp_path)
        monkeypatch.setitem(
            _overlay, "analytics_url", SecretStr("duckdb:///analytics.duckdb")
        )
        observed_at = utcnow() - timedelta(hours=1)
        printers = make_printer("Serviced"), make_printer("Other")
        for printer in printers:
            make_printer_maintenance_log(
                printer, performed_at=utcnow() - timedelta(days=1)
            )
        nudge(JobKind.ANALYTICS_PROJECT)
        work_engine.drain()
        append_duckdb(
            tmp_path / "analytics.duckdb",
            [
                TelemetrySample(
                    printers[0].id,
                    observed_at,
                    TelemetryPrinterState.PRINTING,
                    None,
                    None,
                    None,
                    None,
                    None,
                    None,
                    None,
                )
            ],
            None,
            interval=TelemetryInterval.SECONDS_5,
        )
        return printers[0]

    def test_printer_utilization_answers_for_all_history(
        self, client, auth_headers, serviced
    ):
        response = client.get(
            "/api/v1/analytics/metrics/printer_utilization",
            params={"printer_id": serviced.id},
            headers=auth_headers,
        )

        assert response.status_code == 200, response.text
        [row] = response.json()["rows"]
        assert row["keys"] == {"printer_id": serviced.id}
        assert row["values"]["utilization"]["numerator"] == 5

    def test_since_maintenance_answers_for_all_history(
        self, client, auth_headers, serviced
    ):
        response = client.get(
            "/api/v1/analytics/metrics/since_maintenance", headers=auth_headers
        )

        assert response.status_code == 200, response.text
        hours = [
            row["values"]["elapsed_hours"]["value"] for row in response.json()["rows"]
        ]
        assert hours == [pytest.approx(24, abs=0.1)] * 2

    def test_since_maintenance_answers_for_one_printer(
        self, client, auth_headers, serviced
    ):
        now = utcnow()
        response = client.get(
            "/api/v1/analytics/metrics/since_maintenance",
            params={
                "from": (now - timedelta(days=30)).isoformat(),
                "to": now.isoformat(),
                "printer_id": serviced.id,
            },
            headers=auth_headers,
        )

        assert response.status_code == 200, response.text
        [row] = response.json()["rows"]
        assert row["keys"]["printer_id"] == serviced.id

    def test_refuses_an_open_range_that_starts_in_the_future(
        self, client, auth_headers, serviced
    ):
        response = client.get(
            "/api/v1/analytics/metrics/printer_utilization",
            params={"from": (utcnow() + timedelta(days=1)).isoformat()},
            headers=auth_headers,
        )

        assert response.status_code == 422


class TestMetricSeries:
    path = "/api/v1/analytics/metrics/print_outcomes/series"

    def test_requires_authentication(self, client):
        assert client.get(self.path).status_code == 401

    def test_refuses_a_metric_without_calendar_support(self, client, auth_headers):
        response = client.get(
            "/api/v1/analytics/metrics/queue_wait/series", headers=auth_headers
        )

        assert response.status_code == 422
        assert response.json()["detail"] == "This metric has no calendar series"

    def test_refuses_an_invalid_calendar_timezone(self, client, auth_headers):
        response = client.get(
            self.path, params={"tz": "Unknown/Zone"}, headers=auth_headers
        )

        assert response.status_code == 422
        assert "Unknown IANA timezone" in response.json()["detail"]


class TestFleetHistory:
    def test_requires_authentication(self, client):
        assert client.get("/api/v1/analytics/fleet/history").status_code == 401

    def test_requires_an_administrator(self, client, user_headers):
        reply = client.get(
            "/api/v1/analytics/fleet/history",
            headers=user_headers("fleet-history-viewer"),
        )

        assert reply.status_code == 403
