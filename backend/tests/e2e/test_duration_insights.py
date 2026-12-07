"""A projected fleet deviation becomes an administrator-visible insight through the scheduled job."""

from datetime import timedelta

import pytest
from pydantic import SecretStr

from app.core.config import _overlay
from app.core.time import utcnow
from app.db.models import FilamentProfile, JobKind, PrintJobState
from app.modules.work import nudge
from tests.factories import (
    build_filament_profile,
    build_file,
    build_model,
    build_print_job,
    build_printer,
)
from tests.factories.identity import bearer, build_user

_PATH = "/api/v1/analytics/insights/duration"
_SERIES = "/api/v1/analytics/metrics/duration_accuracy/series"


class TestDurationInsights:
    @pytest.mark.asyncio
    async def test_publishes_duration_evidence_from_the_registered_job(
        self, api, superuser_headers, e2e_db, work_engine, tmp_path, monkeypatch
    ):
        monkeypatch.setitem(_overlay, "data_root", tmp_path)
        monkeypatch.setitem(
            _overlay, "analytics_url", SecretStr("duckdb:///analytics/prints.duckdb")
        )
        target = build_printer(e2e_db, name="Target printer")
        reference = build_printer(e2e_db, name="Reference printer")
        external_filament_id = 1001
        profile = build_filament_profile(
            e2e_db, spoolman_filament_id=external_filament_id
        )
        artifact = build_file(
            e2e_db,
            build_model(e2e_db),
            metadata={"estimated_time_s": 1000, "slicer_name": "OrcaSlicer"},
        )
        # Seed inside the production scheduler's current 30-day observation window.
        observed_at = utcnow() - timedelta(days=1)
        for printer, duration in ((target, 1200), (reference, 1000)):
            for _ in range(30):
                build_print_job(
                    e2e_db,
                    artifact,
                    printer=printer,
                    spool_filament_id=external_filament_id,
                    state=PrintJobState.COMPLETED,
                    finished_at=observed_at,
                    actual_duration_s=duration,
                )

        nudge(JobKind.ANALYTICS_PROJECT)
        work_engine.drain()
        nudge(JobKind.ANALYTICS_INSIGHTS)
        work_engine.drain()

        response = await api.get(_PATH, headers=superuser_headers)
        assert response.status_code == 200, response.text
        [finding] = response.json()
        assert finding["printer_id"] == target.id
        assert finding["filament_profile_id"] == profile.id
        assert finding["direction"] == "slower"
        assert finding["duration_factor"] == 1.2
        assert (finding["cohort"]["numerator"], finding["cohort"]["denominator"]) == (
            30,
            30,
        )
        assert (
            finding["reference"]["numerator"],
            finding["reference"]["denominator"],
        ) == (0, 30)

        # A profile edit after evaluation must not change its captured cohort.
        current_profile = e2e_db.get_one(FilamentProfile, profile.id)
        current_profile.spoolman_filament_id = None
        e2e_db.commit()
        series = await api.get(
            _SERIES,
            headers=superuser_headers,
            params={
                "insight_id": finding["id"],
                "observed_through": finding["observed_through"],
            },
        )
        assert series.status_code == 200, series.text
        [day] = series.json()["rows"]
        assert day["values"]["observation"] == {
            "numerator": 30,
            "denominator": 30,
            "n": 30,
        }

    @pytest.mark.asyncio
    @pytest.mark.parametrize(("authorized", "status"), [(False, 401), (True, 403)])
    async def test_refuses_read_access_outside_the_admin_role(
        self, api, e2e_db, authorized, status
    ):
        headers = bearer(build_user(e2e_db)) if authorized else {}

        response = await api.get(_PATH, headers=headers)

        assert response.status_code == status
