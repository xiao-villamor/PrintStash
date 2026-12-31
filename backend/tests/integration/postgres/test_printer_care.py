"""The hours since each care agree on PostgreSQL, where dates subtract differently.

Print hours are summed in the database, so an error here shows a printer as fine
after its care is due only on installations that use PostgreSQL.
"""

from datetime import timedelta

import pytest
from sqlmodel import Session, create_engine

from app.core.time import utcnow
from app.db.migrate import run_migrations
from app.db.models import MaintenanceCare, PrintJobState
from app.db.url import normalize_database_url
from app.modules.printing.printer_care import (
    change_intervals,
    read_fleet_care,
    read_services,
)
from tests.containers import fresh_postgres_database
from tests.factories import (
    build_file,
    build_metadata,
    build_model,
    build_print_job,
    build_printer,
    build_printer_maintenance_log,
)

HOUR = 3600


class TestPrinterCare:
    def test_counts_the_hours_since_the_latest_service(self):
        url = fresh_postgres_database("printer_care")
        run_migrations(url)
        engine = create_engine(normalize_database_url(url))
        try:
            with Session(engine) as session:
                printer = build_printer(session)
                file = build_file(session, build_model(session))
                build_metadata(session, file, estimated_time_s=5 * HOUR)
                assert printer.id is not None
                now = utcnow()
                for days_ago, hours in ((9, 100), (3, 2), (1, None)):
                    build_print_job(
                        session,
                        file,
                        printer=printer,
                        state=PrintJobState.COMPLETED,
                        actual_duration_s=None if hours is None else hours * HOUR,
                        finished_at=now - timedelta(days=days_ago),
                    )
                ended = now - timedelta(days=2)
                for started_at in (
                    ended - timedelta(hours=1, minutes=30),
                    ended - timedelta(milliseconds=400),
                    ended,
                    ended + timedelta(hours=1),
                ):
                    build_print_job(
                        session,
                        file,
                        printer=printer,
                        state=PrintJobState.COMPLETED,
                        started_at=started_at,
                        finished_at=ended,
                    )
                for unknown in ("start_time_known", "finish_time_known"):
                    build_print_job(
                        session,
                        file,
                        printer=printer,
                        state=PrintJobState.COMPLETED,
                        started_at=ended - timedelta(hours=48),
                        finished_at=ended,
                        **{unknown: False},
                    )
                for category, days_ago in (("Nozzle", 20), ("nozzle", 5)):
                    build_printer_maintenance_log(
                        session,
                        printer,
                        category=category,
                        performed_at=now - timedelta(days=days_ago),
                    )
                change_intervals(session, {MaintenanceCare.NOZZLE: 250})

                care = read_fleet_care(session, [printer.id])
                services = read_services(session, [printer.id], limit=1, offset=1)

                (read,) = care.printers
                (nozzle,) = read.cares
                observed = 1.5 + 4 * 5
                assert read.print_hours == pytest.approx(107 + observed, abs=0.001)
                assert nozzle.print_hours_since == pytest.approx(
                    7 + observed, abs=0.001
                )
                assert care.intervals[-1].print_hours == 250
                assert services.total == 2
                assert services.items[0].category == "Nozzle"
        finally:
            engine.dispose()
