"""E2E: a workshop that upgrades finds a cost for each print it made before.

Releases without production attempts recorded only the job. The upgrade
recovers an attempt for each finished job and settles its receipt in the
background, a page of prints at a time.
"""

from __future__ import annotations

from datetime import timedelta

import pytest
from sqlmodel import col, select

from app.core.time import utcnow
from app.db.models import Job, JobKind, PrintJobState
from app.modules.work import nudge
from tests.factories import a_gcode_artifact, build_print_job, build_printer

PRINTS = 30


class TestPastPrintCosts:
    @pytest.mark.asyncio
    async def test_an_upgrade_settles_past_prints_in_pages(
        self, api, superuser_headers, e2e_db, work_engine
    ) -> None:
        printer = build_printer(e2e_db)
        artifact = a_gcode_artifact(e2e_db, "past")
        finished = utcnow() - timedelta(days=30)
        prints = [
            build_print_job(
                e2e_db,
                artifact,
                printer=printer,
                state=PrintJobState.COMPLETED,
                started_at=finished - timedelta(hours=1),
                finished_at=finished,
            ).id
            for _ in range(PRINTS)
        ]

        nudge(JobKind.PRINTING_BACKFILL)
        work_engine.drain()

        for job_id in (prints[0], prints[-1]):
            listed = await api.get(
                f"/api/v1/print-jobs/{job_id}/attempts", headers=superuser_headers
            )
            [attempt] = listed.json()["items"]
            cost = await api.get(
                f"/api/v1/production-attempts/{attempt['id']}/cost",
                headers=superuser_headers,
            )
            assert cost.status_code == 200, cost.text
            assert cost.json()["version"] == 1
        subjects = e2e_db.exec(
            select(Job.subject_key).where(col(Job.kind) == JobKind.PRINTING_SETTLE)
        ).all()
        assert len(subjects) <= 2
