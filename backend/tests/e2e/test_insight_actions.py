"""Insight actions persist per user and constrain subsequent queue estimates."""

from datetime import timedelta

import pytest
from pydantic import SecretStr

from app.core.config import _overlay
from app.core.time import utcnow
from app.db.models import InsightDirection, JobKind, PrintJobState
from app.modules.analytics.insight_statistics import DurationFinding, PrinterCohort
from app.modules.analytics.insights import reconcile_duration
from app.modules.work import nudge
from tests.factories import (
    build_filament_profile,
    build_file,
    build_model,
    build_print_job,
    build_printer,
)
from tests.factories.identity import bearer, build_user

_INSIGHTS = "/api/v1/analytics/insights/duration"
_FEEDBACK = "/api/v1/analytics/insights"
_QUEUE_ADVICE = "/api/v1/fleet/queue-advice"
_EXTERNAL_FILAMENT = 5011


@pytest.fixture
def active_finding(e2e_db):
    printer = build_printer(e2e_db)
    profile = build_filament_profile(e2e_db, spoolman_filament_id=_EXTERNAL_FILAMENT)
    file = build_file(
        e2e_db,
        build_model(e2e_db),
        metadata={
            "estimated_time_s": 1000,
            "slicer_name": "OrcaSlicer",
            "material_type": "PLA",
        },
    )
    reconcile_duration(
        e2e_db,
        utcnow(),
        [
            DurationFinding(
                PrinterCohort(printer.id, profile.id, "OrcaSlicer"),
                InsightDirection.SLOWER,
                40,
                35,
                40,
                5,
                1.25,
                0.001,
            )
        ],
    )
    e2e_db.commit()
    return file, printer


class TestInsightActions:
    @pytest.mark.asyncio
    async def test_dismisses_only_for_the_actor(
        self, api, superuser_headers, active_finding, e2e_db
    ):
        other = bearer(build_user(e2e_db, superuser=True))
        [finding] = (await api.get(_INSIGHTS, headers=superuser_headers)).json()
        response = await api.put(
            f"{_FEEDBACK}/{finding['id']}/feedback",
            headers=superuser_headers,
            json={"opened_at": finding["opened_at"], "action": "dismiss"},
        )

        assert response.status_code == 204, response.text
        assert (await api.get(_INSIGHTS, headers=superuser_headers)).json() == []
        assert (await api.get(_INSIGHTS, headers=other)).json()[0]["id"] == finding[
            "id"
        ]

    @pytest.mark.asyncio
    @pytest.mark.parametrize("helpful", [True, False])
    async def test_saves_feedback(
        self, api, superuser_headers, active_finding, helpful
    ):
        [finding] = (await api.get(_INSIGHTS, headers=superuser_headers)).json()
        await api.put(
            f"{_FEEDBACK}/{finding['id']}/feedback",
            headers=superuser_headers,
            json={
                "opened_at": finding["opened_at"],
                "action": "rate",
                "helpful": helpful,
            },
        )

        assert (await api.get(_INSIGHTS, headers=superuser_headers)).json()[0][
            "helpful"
        ] is helpful

    @pytest.mark.asyncio
    async def test_resumes_after_snooze(
        self, api, superuser_headers, active_finding, monkeypatch
    ):
        [finding] = (await api.get(_INSIGHTS, headers=superuser_headers)).json()
        response = await api.put(
            f"{_FEEDBACK}/{finding['id']}/feedback",
            headers=superuser_headers,
            json={"opened_at": finding["opened_at"], "action": "snooze", "days": 7},
        )

        assert response.status_code == 204
        assert (await api.get(_INSIGHTS, headers=superuser_headers)).json() == []
        future = utcnow() + timedelta(days=8)
        monkeypatch.setattr("app.modules.analytics.insights.utcnow", lambda: future)
        assert (await api.get(_INSIGHTS, headers=superuser_headers)).json()[0][
            "id"
        ] == finding["id"]

    @pytest.mark.asyncio
    async def test_reuses_the_confirmation_receipt(
        self, api, superuser_headers, active_finding
    ):
        [finding] = (await api.get(_INSIGHTS, headers=superuser_headers)).json()
        path = f"{_INSIGHTS}/{finding['id']}/correction"
        command = {"observed_through": finding["observed_through"], "confirmed": True}
        applied = await api.put(path, headers=superuser_headers, json=command)
        replayed = await api.put(path, headers=superuser_headers, json=command)

        assert applied.status_code == replayed.status_code == 200
        assert (
            applied.json()
            == replayed.json()
            == {
                "finding_id": finding["id"],
                "observed_through": finding["observed_through"],
                "factor": 1.25,
            }
        )

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("confirmed", "observation", "status"),
        [(False, "same", 422), (True, "stale", 409)],
    )
    async def test_refuses_unconfirmed_or_stale_actions(
        self, api, superuser_headers, active_finding, confirmed, observation, status
    ):
        [finding] = (await api.get(_INSIGHTS, headers=superuser_headers)).json()
        result = await api.put(
            f"{_INSIGHTS}/{finding['id']}/correction",
            headers=superuser_headers,
            json={
                "confirmed": confirmed,
                "observed_through": finding["observed_through"]
                if observation == "same"
                else "2020-01-01T00:00:00Z",
            },
        )

        assert result.status_code == status
        assert (await api.get(_INSIGHTS, headers=superuser_headers)).json()[0][
            "applied_factor"
        ] is None

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("filament", "expected"),
        [(_EXTERNAL_FILAMENT, 1250), (_EXTERNAL_FILAMENT + 1, None)],
    )
    async def test_limits_corrected_estimates_to_the_matching_cohort(
        self, api, superuser_headers, active_finding, filament, expected
    ):
        file, printer = active_finding
        [finding] = (await api.get(_INSIGHTS, headers=superuser_headers)).json()
        await api.put(
            f"{_INSIGHTS}/{finding['id']}/correction",
            headers=superuser_headers,
            json={"observed_through": finding["observed_through"], "confirmed": True},
        )

        response = await api.get(
            _QUEUE_ADVICE,
            headers=superuser_headers,
            params={
                "file_id": file.id,
                "printer_id": printer.id,
                "spool_filament_id": filament,
            },
        )

        assert response.status_code == 200, response.text
        actual = response.json()["estimate"]
        assert actual == (
            {"corrected_seconds": expected, "slicer_seconds": 1000, "factor": 1.25}
            if expected
            else None
        )


class TestQueueAdvice:
    @pytest.mark.asyncio
    async def test_warns_about_the_projected_combination(
        self, api, superuser_headers, e2e_db, work_engine, tmp_path, monkeypatch
    ):
        monkeypatch.setitem(_overlay, "data_root", tmp_path)
        monkeypatch.setitem(
            _overlay, "analytics_url", SecretStr("duckdb:///analytics/prints.duckdb")
        )
        file = build_file(
            e2e_db, build_model(e2e_db), metadata={"material_type": "PLA"}
        )
        printer = build_printer(e2e_db)
        for state in [PrintJobState.FAILED] * 3 + [
            PrintJobState.COMPLETED,
            PrintJobState.CANCELLED,
        ]:
            build_print_job(
                e2e_db, file, printer=printer, state=state, finished_at=utcnow()
            )
        nudge(JobKind.ANALYTICS_PROJECT)
        work_engine.drain()

        response = await api.get(
            _QUEUE_ADVICE,
            headers=superuser_headers,
            params={"file_id": file.id, "printer_id": printer.id},
        )

        assert response.status_code == 200, response.text
        assert response.json()["risk"] == {"failed": 3, "completed": 1}

    @pytest.mark.asyncio
    async def test_requires_printer_access(self, api, e2e_db):
        user = bearer(build_user(e2e_db))
        file = build_file(e2e_db, build_model(e2e_db))
        printer = build_printer(e2e_db)

        response = await api.get(
            _QUEUE_ADVICE,
            headers=user,
            params={"file_id": file.id, "printer_id": printer.id},
        )

        assert response.status_code in {403, 404}
