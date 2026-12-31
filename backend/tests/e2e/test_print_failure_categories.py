"""Failure classifications survive manual logging, correction and projection."""

import pytest
from pydantic import SecretStr

from app.core.config import _overlay
from app.core.time import utcnow
from app.db.models import FailureCategory, JobKind, PrintJobState
from app.modules.analytics.metric_catalog import MetricKind
from app.modules.analytics.metric_reads import Measurement, MetricReport, Rate
from app.modules.analytics.reads import catalog_metric
from app.modules.identity.auth import create_access_token
from app.modules.work import nudge
from tests.factories.analytics import build_statistics_vault
from tests.factories.library import build_file, build_model
from tests.factories.print_reviews import build_print_review
from tests.factories.printers import build_print_job


@pytest.fixture
def make_failure_vault(e2e_db, monkeypatch, tmp_path):
    monkeypatch.setitem(_overlay, "data_root", tmp_path)
    monkeypatch.setitem(
        _overlay, "analytics_url", SecretStr("duckdb:///analytics/prints.duckdb")
    )
    return lambda: build_statistics_vault(e2e_db)


class TestPrintFailureClassification:
    @pytest.mark.asyncio
    async def test_correction_reaches_the_catalog(
        self, api, superuser_headers, e2e_db, work_engine, make_failure_vault
    ):
        vault = make_failure_vault()
        private_model = build_model(e2e_db, collection=vault.restricted)
        build_print_job(
            e2e_db,
            build_file(e2e_db, private_model),
            printer=vault.printer,
            state=PrintJobState.FAILED,
        )
        model_path = f"/api/v1/models/{vault.model.id}/print-jobs"
        payload = {
            "printer_id": vault.printer.id,
            "file_id": vault.artifact.id,
            "state": "failed",
            "failure_category": "adhesion",
        }
        created = await api.post(model_path, json=payload, headers=superuser_headers)
        assert created.status_code == 200, created.text
        assert created.json()["failure_category"] == "adhesion"
        job_id = created.json()["id"]

        nudge(JobKind.ANALYTICS_PROJECT)
        work_engine.drain()
        corrected = await api.patch(
            f"/api/v1/models/print-jobs/{job_id}/failure-category",
            json={"failure_category": "clog"},
            headers=superuser_headers,
        )
        assert corrected.status_code == 200, corrected.text
        history = await api.get(model_path, headers=superuser_headers)
        [updated] = [row for row in history.json() if row["id"] == job_id]
        assert updated["failure_category"] == "clog"
        printer_history = await api.get(
            f"/api/v1/models/stats/prints/printers/{vault.printer.id}/jobs",
            params={"period": "all", "end_at": utcnow().isoformat()},
            headers=superuser_headers,
        )
        assert printer_history.status_code == 200, printer_history.text
        assert {row["failure_category"] for row in printer_history.json()["items"]} >= {
            "unknown",
            "clog",
        }

        work_engine.drain()
        report = catalog_metric(e2e_db, vault.viewer, MetricKind.FAILURES_BY_CATEGORY)
        assert isinstance(report, MetricReport)
        assert {
            row.keys["failure_category"]: row.values["failed"] for row in report.rows
        } == {
            "clog": Measurement(1, 1),
            "unknown": Measurement(1, 1),
        }

    @pytest.mark.asyncio
    async def test_a_bad_verdict_reaches_the_catalog(
        self, api, superuser_headers, e2e_db, work_engine, make_failure_vault
    ):
        vault = make_failure_vault()
        nudge(JobKind.ANALYTICS_PROJECT)
        work_engine.drain()

        verdict = await api.put(
            f"/api/v1/print-jobs/{vault.manual.id}/review",
            json={"verdict": "bad", "failure_category": "layer_shift"},
            headers=superuser_headers,
        )
        assert verdict.status_code == 200, verdict.text
        work_engine.drain()

        causes = catalog_metric(e2e_db, vault.viewer, MetricKind.FAILURES_BY_CATEGORY)
        rate = catalog_metric(e2e_db, vault.viewer, MetricKind.SUCCESS_RATE)
        assert isinstance(causes, MetricReport)
        assert isinstance(rate, MetricReport)
        assert {row.keys["failure_category"] for row in causes.rows} == {
            "layer_shift",
            "unknown",
        }
        assert rate.rows[0].values["success_rate"] == Rate(0, 2, 2)

    @pytest.mark.asyncio
    async def test_breakdown_reaches_the_api_for_a_collection_viewer(
        self, api, work_engine, make_failure_vault
    ):
        vault = make_failure_vault()
        nudge(JobKind.ANALYTICS_PROJECT)
        work_engine.drain()
        token = create_access_token(
            vault.viewer.id, vault.viewer.username, scope="read"
        )

        result = await api.get(
            "/api/v1/analytics/metrics/failures_by_category",
            headers={"Authorization": f"Bearer {token}"},
        )

        assert result.status_code == 200, result.text
        body = result.json()
        assert body["metric"] == "failures_by_category"
        assert {
            row["keys"]["failure_category"]: row["values"]["failed"]["value"]
            for row in body["rows"]
        } == {"unknown": 1}

    @pytest.mark.asyncio
    async def test_breakdown_names_the_collections_it_groups_by(
        self, api, superuser_headers, work_engine, make_failure_vault
    ):
        vault = make_failure_vault()
        nudge(JobKind.ANALYTICS_PROJECT)
        work_engine.drain()

        result = await api.get(
            "/api/v1/analytics/metrics/collection_totals", headers=superuser_headers
        )

        assert result.status_code == 200, result.text
        assert result.json()["labels"]["collections"] == {
            str(vault.visible.id): "Visible"
        }

    @pytest.mark.asyncio
    async def test_splits_failures_by_the_printer_they_happened_on(
        self, api, superuser_headers, work_engine, make_failure_vault
    ):
        vault = make_failure_vault()
        nudge(JobKind.ANALYTICS_PROJECT)
        work_engine.drain()

        result = await api.get(
            "/api/v1/analytics/metrics/failures_by_printer", headers=superuser_headers
        )

        assert result.status_code == 200, result.text
        body = result.json()
        assert [row["keys"] for row in body["rows"]] == [
            {"printer_id": vault.printer.id, "failure_category": "unknown"}
        ]
        assert body["labels"]["printers"] == {str(vault.printer.id): "Workshop"}

    @pytest.mark.asyncio
    async def test_breakdown_rejects_a_filter_the_metric_lacks(
        self, api, superuser_headers, work_engine, make_failure_vault
    ):
        make_failure_vault()
        nudge(JobKind.ANALYTICS_PROJECT)
        work_engine.drain()

        result = await api.get(
            "/api/v1/analytics/metrics/library_growth",
            params={"printer_id": 1},
            headers=superuser_headers,
        )

        assert result.status_code == 422
        assert result.json()["detail"] == "This metric does not support printer_id"

    @pytest.mark.asyncio
    @pytest.mark.parametrize("role, status", [("anonymous", 401), ("viewer", 403)])
    async def test_rejects_unauthorized_corrections(
        self, api, make_failure_vault, role, status
    ):
        vault = make_failure_vault()
        headers = {}
        if role == "viewer":
            token = create_access_token(
                vault.viewer.id, vault.viewer.username, scope="write"
            )
            headers["Authorization"] = f"Bearer {token}"
        result = await api.patch(
            f"/api/v1/models/print-jobs/{vault.failed.id}/failure-category",
            headers=headers,
            json={"failure_category": "clog"},
        )
        assert result.status_code == status, result.text

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "target, category, status",
        [
            ("manual", "clog", 409),
            ("failed", "unlisted", 422),
            ("missing", "adhesion", 404),
        ],
    )
    async def test_rejects_invalid_corrections(
        self, api, superuser_headers, make_failure_vault, target, category, status
    ):
        vault = make_failure_vault()
        job_id = (
            vault.failed.id + 100 if target == "missing" else getattr(vault, target).id
        )
        result = await api.patch(
            f"/api/v1/models/print-jobs/{job_id}/failure-category",
            headers=superuser_headers,
            json={"failure_category": category},
        )
        assert result.status_code == status, result.text

    @pytest.mark.asyncio
    async def test_an_answered_print_keeps_the_cause_of_its_answer(
        self, api, superuser_headers, e2e_db, make_failure_vault
    ):
        vault = make_failure_vault()
        build_print_review(
            e2e_db, vault.failed, failure_category=FailureCategory.ADHESION
        )

        result = await api.patch(
            f"/api/v1/models/print-jobs/{vault.failed.id}/failure-category",
            headers=superuser_headers,
            json={"failure_category": "clog"},
        )

        assert result.status_code == 409, result.text
        assert result.json()["detail"]["code"] == "failure_category_set_by_review"
