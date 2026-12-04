"""Run the production ClickHouse layout and query without a separate server."""

import json
from dataclasses import asdict
from datetime import datetime

from chdb.session import Session

from app.db.models import PrintJobState
from app.modules.analytics.clickhouse_projection import (
    live_monthly_query,
    print_table_ddl,
)
from app.modules.analytics.duckdb_projection import (
    project_print_jobs,
    projected_monthly_totals,
)
from tests.factories import build_file, build_model, build_print_job, build_printer


class TestEmbeddedClickHouse:
    def test_matches_duckdb_after_a_printer_correction(self, db_session, tmp_path):
        old = build_printer(db_session)
        current = build_printer(db_session)
        job = build_print_job(
            db_session,
            build_file(db_session, build_model(db_session)),
            printer=old,
            state=PrintJobState.COMPLETED,
            finished_at=datetime(2026, 1, 15),
            cost=2.5,
            filament_g_effective=25,
        )
        duck_path = tmp_path / "prints.duckdb"
        project_print_jobs(db_session, duck_path)
        db_session.commit()
        job.printer_id = current.id
        job.cost = 7
        db_session.commit()
        project_print_jobs(db_session, duck_path)
        db_session.commit()
        expected = [asdict(item) for item in projected_monthly_totals(duck_path)]
        for row in expected:
            row["month"] = row["month"].isoformat()

        with Session(str(tmp_path / "clickhouse")) as clickhouse:
            clickhouse.query(print_table_ddl("analytics_print_job"))
            changes = [
                (1, old.id, old.name, 2.5, 1),
                (1, old.id, old.name, 2.5, -1),
                (2, current.id, current.name, 7, 1),
            ]
            rows = [
                {
                    "id": job.id,
                    "revision": revision,
                    "printer_id": printer_id,
                    "printer_name": name,
                    "occurred_at": "2026-01-15 00:00:00",
                    "state": "completed",
                    "filament_g": 25,
                    "cost": cost,
                    "sign": sign,
                }
                for revision, printer_id, name, cost, sign in changes
            ]
            clickhouse.query(
                "INSERT INTO analytics_print_job FORMAT JSONEachRow\n"
                + "\n".join(map(json.dumps, rows))
            )
            result = clickhouse.query(
                live_monthly_query()
                + " SETTINGS output_format_json_quote_64bit_integers = 0",
                "JSONEachRow",
            )

        assert [json.loads(line) for line in str(result).splitlines()] == expected
