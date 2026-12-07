"""The operator command exports the configured vault through embedded DuckDB."""

import json
import os
import subprocess
import sys
from datetime import UTC, datetime

import pytest
from sqlmodel import Session, create_engine

from app.db.migrate import run_migrations
from app.db.models import PrintJobState
from tests.containers import fresh_postgres_database
from tests.factories import build_file, build_model, build_print_job, build_printer
from tests.paths import BACKEND_DIR


@pytest.fixture(
    params=["sqlite", pytest.param("postgresql", marks=pytest.mark.postgres)]
)
def reporting_vault(request, tmp_path):
    if request.param == "sqlite":
        url = f"sqlite:///{tmp_path / 'reporting.db'}"
    else:
        url = fresh_postgres_database("monthly_prints")
    run_migrations(url)
    engine = create_engine(url)
    try:
        with Session(engine) as session:
            yield url, session
    finally:
        engine.dispose()


class TestMonthlyPrintStatistics:
    def test_exports_the_configured_vault(self, reporting_vault, tmp_path):
        url, session = reporting_vault
        printer = build_printer(session, name="Workshop")
        build_print_job(
            session,
            build_file(session, build_model(session)),
            printer=printer,
            state=PrintJobState.COMPLETED,
            finished_at=datetime(2026, 2, 1, tzinfo=UTC),
            filament_g_effective=25,
            cost=0.5,
        )

        result = subprocess.run(
            [sys.executable, "-m", "scripts.monthly_print_statistics"],
            cwd=BACKEND_DIR,
            env={**os.environ, "VAULT_DB_URL": url, "VAULT_DATA_ROOT": str(tmp_path)},
            text=True,
            capture_output=True,
            check=True,
            timeout=30,
        )

        assert json.loads(result.stdout) == [
            {
                "month": "2026-02-01",
                "printer_id": printer.id,
                "printer_name": "Workshop",
                "completed": 1,
                "failed": 0,
                "cancelled": 0,
                "filament_g": 25,
                "total_cost": 0.5,
                "known_filament": 1,
                "known_cost": 1,
            }
        ]

    def test_leaves_a_missing_sqlite_vault_absent(self, tmp_path):
        db_path = tmp_path / "missing.db"

        result = subprocess.run(
            [sys.executable, "-m", "scripts.monthly_print_statistics"],
            cwd=BACKEND_DIR,
            env={
                **os.environ,
                "VAULT_DB_URL": f"sqlite:///{db_path}",
                "VAULT_DATA_ROOT": str(tmp_path),
            },
            text=True,
            capture_output=True,
            timeout=30,
        )

        assert result.returncode == 1
        assert (
            result.stderr.strip()
            == "Could not read the configured vault or build the DuckDB report."
        )
        assert not db_path.exists()
