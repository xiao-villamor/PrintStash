"""A vault that kept 5 °C as the chamber of a Bambu printer forgets it on upgrade.

The reading was a constant of the firmware. Anything that may be a measurement,
on a Bambu printer or on another one, has to survive the repair untouched.
"""

from collections.abc import Iterator

import pytest
from sqlalchemy import Engine, create_engine, text
from sqlmodel import Session, col, select

from alembic import command
from app.db.migrate import _alembic_config, run_migrations
from app.db.models import (
    AnalyticsChange,
    AnalyticsFactKind,
    PrinterProvider,
    PrintTelemetrySummary,
)
from tests.containers import fresh_postgres_database
from tests.factories import a_gcode_artifact, build_print_job, build_printer
from tests.factories.analytics import build_print_telemetry_summary
from tests.factories.migration_rows import orm_writable

_PREVIOUS = "74c685cdd152"
_BAMBU = PrinterProvider.BAMBU_LAN
_OTHER = PrinterProvider.MOONRAKER


@pytest.fixture(
    params=["sqlite", pytest.param("postgresql", marks=pytest.mark.postgres)]
)
def url(request: pytest.FixtureRequest, tmp_path) -> str:
    """A vault at the release before the repair."""
    if request.param == "sqlite":
        address = f"sqlite:///{tmp_path / 'vault.db'}"
        command.upgrade(_alembic_config(address), _PREVIOUS)
        return address
    address = fresh_postgres_database("bambu_chamber")
    run_migrations(address)
    command.downgrade(_alembic_config(address), _PREVIOUS)
    return address


@pytest.fixture
def engine(url: str) -> Iterator[Engine]:
    engine = create_engine(url)
    yield engine
    engine.dispose()


@pytest.fixture
def summarise(engine: Engine):
    """Keep one print with these chamber readings, already in Statistics."""

    def _summarise(
        provider: PrinterProvider, peak: float | None, mean: float | None
    ) -> int:
        with orm_writable(engine), Session(engine) as session:
            job = build_print_job(
                session,
                a_gcode_artifact(session, "Bracket"),
                printer=build_printer(session, provider=provider),
            )
            build_print_telemetry_summary(
                session, job, chamber_peak_c=peak, chamber_mean_c=mean
            )
            assert job.id is not None
            job_id = job.id
        with engine.begin() as connection:
            connection.execute(
                text("UPDATE analytics_changes SET applied_revision = revision")
            )
        return job_id

    return _summarise


def _chamber(engine: Engine, job_id: int) -> tuple[float | None, float | None]:
    with Session(engine) as session:
        summary = session.get_one(PrintTelemetrySummary, job_id)
        return summary.chamber_peak_c, summary.chamber_mean_c


def _pending(engine: Engine) -> set[tuple[str, int]]:
    with Session(engine) as session:
        return set(
            session.exec(
                select(AnalyticsChange.fact_kind, AnalyticsChange.subject_id).where(
                    col(AnalyticsChange.revision)
                    > col(AnalyticsChange.applied_revision)
                )
            )
        )


class TestBambuChamberConstantMigration:
    def test_forgets_the_constant_of_a_bambu_printer(
        self, url, engine, summarise
    ) -> None:
        job_id = summarise(_BAMBU, 5, 5)

        run_migrations(url)

        assert _chamber(engine, job_id) == (None, None)

    @pytest.mark.parametrize(
        ("provider", "peak", "mean"),
        [
            pytest.param(_BAMBU, 5, 4.6, id="bambu-warmed-up-to-5"),
            pytest.param(_BAMBU, 41, 38.5, id="bambu-measured"),
            pytest.param(_BAMBU, None, None, id="bambu-without-readings"),
            pytest.param(_OTHER, 5, 5, id="another-provider"),
        ],
    )
    def test_keeps_what_may_be_a_measurement(
        self, url, engine, summarise, provider, peak, mean
    ) -> None:
        job_id = summarise(provider, peak, mean)

        run_migrations(url)

        assert _chamber(engine, job_id) == (peak, mean)
        assert _pending(engine) == set()

    def test_statistics_reads_again_only_the_repaired_prints(
        self, url, engine, summarise
    ) -> None:
        repaired = [summarise(_BAMBU, 5, 5), summarise(_BAMBU, 5, 5)]
        summarise(_OTHER, 5, 5)

        run_migrations(url)

        assert _pending(engine) == {
            (kind, job_id)
            for kind in (
                AnalyticsFactKind.PRINT_JOB,
                AnalyticsFactKind.PRINT_TELEMETRY_SUMMARY,
            )
            for job_id in repaired
        }
