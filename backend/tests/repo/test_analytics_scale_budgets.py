"""Measure production analytics readers at the supported load."""

import os
import sqlite3
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from statistics import median, quantiles
from time import perf_counter

import pytest
from pydantic import SecretStr
from sqlmodel import col, select

from app.core.config import _overlay
from app.core.telemetry_sampling import TelemetryInterval
from app.db.models import File, JobKind, Model
from app.modules.analytics import duckdb_projection
from app.modules.analytics.drilldown import duck_printer_job_page
from app.modules.analytics.duckdb_metrics import DuckDBMetricReader
from app.modules.analytics.duckdb_telemetry import ensure_duckdb_ledger
from app.modules.analytics.layout import TELEMETRY_TARGET_COLUMNS
from app.modules.analytics.metric_catalog import (
    CALENDAR_SCALARS,
    METRICS,
    CalendarGrain,
    MetricKind,
    MetricPermission,
    MetricSource,
    QueryClass,
)
from app.modules.analytics.metric_reads import (
    AllFacts,
    Calendar,
    Measurement,
    MetricFilters,
    MetricRequest,
    MetricRow,
    MetricScope,
    VisibleArtifacts,
    VisibleModel,
    VisiblePrint,
    VisiblePrints,
)
from app.modules.analytics.outcomes import (
    PrintCombination,
    duck_build_outcomes,
    duck_combination_outcomes,
)
from app.modules.analytics.rollups import rebuild_duck_rollups
from app.modules.analytics.series import (
    GaugeSeries,
    SeriesName,
    TelemetrySeries,
    read_series,
)
from app.modules.analytics.telemetry_series import (
    TemperatureSeries,
    read_temperature_series,
)
from app.modules.work import nudge
from tests.factories import (
    build_collection,
    build_design_version,
    build_model,
    build_printer,
)
from tests.factories.library_scale import build_library_at_scale
from tests.factories.print_history_scale import build_print_history_at_scale

pytestmark = pytest.mark.scale

_PRINTERS = 10
_PRINTS = 100_000
_OUTCOME_TOTALS = {"completed": 93_000, "failed": 5_000, "cancelled": 2_000}
_START = datetime(2026, 1, 1, tzinfo=UTC)
_DAYS = int(os.environ.get("PRINTSTASH_ANALYTICS_SCALE_DAYS", "365"))
_SAMPLES_PER_PRINTER = _DAYS * 86400 // 5
_BUDGET = 0.3


def _p95(read: Callable[[], object]) -> float:
    read()
    samples = []
    for _ in range(20):
        before = perf_counter()
        read()
        samples.append(perf_counter() - before)
    return quantiles(samples, n=20, method="inclusive")[-1]


def _assert_series() -> TemperatureSeries:
    result = read_temperature_series(
        1, _START, _START + timedelta(days=_DAYS), interval=TelemetryInterval.SECONDS_5
    )
    assert isinstance(result, TemperatureSeries)
    assert len(result.points) <= 720
    assert sum(point.samples for point in result.points) == _SAMPLES_PER_PRINTER
    assert (
        max(
            point.nozzle_max_c
            for point in result.points
            if point.nozzle_max_c is not None
        )
        == 220
    )
    return result


def _assert_columnar_series(timezone: str) -> None:
    end = _START + timedelta(days=_DAYS)
    result = read_series(
        1,
        (SeriesName.NOZZLE, SeriesName.FAN),
        _START,
        end,
        timezone,
        None,
        interval=TelemetryInterval.SECONDS_5,
    )
    assert isinstance(result, TelemetrySeries)
    assert len(result.t) <= 720
    assert sum(point.received for point in result.coverage) == _SAMPLES_PER_PRINTER
    nozzle = result.series[SeriesName.NOZZLE]
    assert isinstance(nozzle, GaugeSeries)
    assert max(value for value in nozzle.max if value is not None) == 220
    assert len(result.state) == _DAYS * 24
    assert result.state[0].starts_at == _START
    assert result.state[-1].ends_at == end
    assert not result.gaps


class TestDuckDBAnalyticsAtScale:
    @pytest.fixture
    def analytics(self, monkeypatch, tmp_path):
        monkeypatch.setitem(
            _overlay, "analytics_url", SecretStr("duckdb:///analytics.duckdb")
        )
        monkeypatch.setitem(_overlay, "data_root", tmp_path)
        path = tmp_path / "analytics.duckdb"
        with duckdb_projection.connect(path) as engine:
            duckdb_projection._ensure_table(engine, "print_job")
            engine.execute(
                """
                INSERT INTO print_job (id, revision, printer_id, printer_name, occurred_at, state, filament_g, cost, model_id, material_type)
                SELECT i + 1, 1, i % 10 + 1, 'printer', TIMESTAMP '2026-01-01' + (i % 365) * INTERVAL 1 DAY,
                       'completed', 25, 2.5, i % 997 + 1, 'PLA'
                FROM range(?) AS r(i)
                """,
                [_PRINTS],
            )
            duckdb_projection._build_monthly(engine)
            duck_build_outcomes(engine)
            engine.execute(
                "CREATE INDEX analytics_by_printer ON print_job (printer_id)"
            )
            engine.execute("CREATE INDEX analytics_by_model ON print_job (model_id)")
        return path

    def test_reads_monthly_totals_within_budget(self, analytics):
        def read():
            groups = duckdb_projection.projected_monthly_totals(analytics)
            assert sum(item.completed for item in groups) == _PRINTS

        elapsed = _p95(read)
        print(f"DuckDB monthly p95 ({_PRINTS} jobs): {elapsed:.3f}s")
        assert elapsed < _BUDGET

    def test_reads_compound_outcomes_within_budget(self, analytics):
        combo = PrintCombination(1, 1, "PLA")

        def read():
            with duckdb_projection.connect(analytics) as engine:
                assert duck_combination_outcomes(engine, combo).completed == 11

        elapsed = _p95(read)
        print(f"DuckDB lookup p95 ({_PRINTS} jobs): {elapsed:.3f}s")
        assert elapsed < 0.05

    def test_reads_printer_drilldown_within_budget(self, analytics):
        def read():
            with duckdb_projection.connect(analytics) as engine:
                page = duck_printer_job_page(engine, 1, 30)
                assert len(page) == 30
                next_page = duck_printer_job_page(engine, 1, 30, page[-1].cursor)
                assert not {item.id for item in page} & {item.id for item in next_page}

        elapsed = _p95(read)
        print(f"DuckDB drilldown p95 ({_PRINTS} jobs): {elapsed:.3f}s")
        assert elapsed < 0.2

    @pytest.fixture(scope="class")
    @classmethod
    def telemetry_at_scale(cls, tmp_path_factory):
        path = tmp_path_factory.mktemp("analytics-scale") / "analytics.duckdb"
        with duckdb_projection.connect(path) as engine:
            ensure_duckdb_ledger(engine)
            # Seed by month in the production sort order. The generator bypasses
            # dedupe bookkeeping to measure the reader independently of ingestion.
            months = engine.execute(
                """
                SELECT start_at, least(start_at + INTERVAL 1 MONTH, TIMESTAMP '2026-01-01' + ? * INTERVAL 1 DAY)
                FROM generate_series(TIMESTAMP '2026-01-01', TIMESTAMP '2026-01-01' + (? - 1) * INTERVAL 1 DAY,
                                     INTERVAL 1 MONTH) AS dates(start_at)
                """,
                [_DAYS, _DAYS],
            ).fetchall()
            clauses = []
            targets = ", ".join(
                f"NULL::DOUBLE AS {column}" for column in TELEMETRY_TARGET_COLUMNS
            )
            for start, end in months:
                table = f"printer_telemetry_{start.year:04d}{start.month:02d}"
                engine.execute(
                    f"""
                    CREATE TABLE {table} AS
                    SELECT p AS printer_id, sample AS sampled_at,
                           CASE WHEN date_part('hour', sample) % 2 = 0 THEN 'printing' ELSE 'idle' END AS state,
                           NULL::BIGINT AS print_job_id,
                           200.0 + 20 * (date_part('minute', sample) % 2) AS nozzle_c,
                           50.0 AS bed_c, NULL::DOUBLE AS chamber_c, NULL::DOUBLE AS progress,
                           0.0 AS fan, NULL::DOUBLE AS speed, {targets}
                    FROM range(1, ?) AS printers(p)
                    CROSS JOIN range(?::TIMESTAMP, ?::TIMESTAMP, INTERVAL 5 SECOND) AS samples(sample)
                    ORDER BY printer_id, sampled_at
                    """,
                    [_PRINTERS + 1, start, end],
                )
                clauses.append(f"SELECT * FROM {table}")
            engine.execute(
                "CREATE OR REPLACE VIEW printer_telemetry AS "
                + " UNION ALL ".join(clauses)
            )
            rebuild_duck_rollups(engine)
        return path

    @pytest.fixture
    def telemetry(self, telemetry_at_scale, monkeypatch):
        monkeypatch.setitem(
            _overlay, "analytics_url", SecretStr("duckdb:///analytics.duckdb")
        )
        monkeypatch.setitem(_overlay, "data_root", telemetry_at_scale.parent)

    def test_reads_temperature_series_within_budget(self, telemetry):
        elapsed = _p95(_assert_series)
        print(
            f"DuckDB series p95 ({_SAMPLES_PER_PRINTER * _PRINTERS} readings): {elapsed:.3f}s"
        )
        assert elapsed < _BUDGET

    @pytest.mark.parametrize("timezone", ["UTC", "Asia/Kathmandu"])
    def test_reads_columnar_series_within_budget(self, telemetry, timezone):
        elapsed = _p95(lambda: _assert_columnar_series(timezone))
        print(
            f"DuckDB columnar series p95 ({_SAMPLES_PER_PRINTER * _PRINTERS} readings, {timezone}): {elapsed:.3f}s"
        )
        assert elapsed < _BUDGET


_MODELS = 100_000
_PRINTED_MODELS = 20_000
_CATALOG_END = _START + timedelta(days=365)
# These list one row per Model, up to 81,400 of them here, and building that
# many rows in Python alone exceeds the budget. No endpoint serves them yet; the
# first one to do so must page them.
_UNBOUNDED_MODEL_LISTS = frozenset(
    (MetricKind.TOP_MODELS, MetricKind.UNPRINTED_MODELS, MetricKind.PRINTED_REVISIONS)
)
_INTERACTIVE = tuple(
    kind
    for kind, definition in METRICS.items()
    if definition.query_class is QueryClass.INTERACTIVE
    and kind not in _UNBOUNDED_MODEL_LISTS
)
# Every interactive measure that also answers a daily graph, including the
# monthly printer totals, which then hold one row per printer and day.
_DAILY = tuple(
    kind
    for kind in _INTERACTIVE
    if kind in CALENDAR_SCALARS or METRICS[kind].default_grain is not None
)
# A year of daily printer totals groups every print by printer and day: about
# three times the work of the other daily series. Hosted runners measure it at
# 0.32-0.37 s against 0.1 s on a workstation, so it has its own budget.
_DAILY_BUDGETS = {MetricKind.MONTHLY_PRINTER_TOTALS: 0.5}


def _seed_catalog(engine) -> None:
    for table in duckdb_projection.STATISTICS_TABLES:
        duckdb_projection._ensure_statistics_table(
            engine, duckdb_projection.analytics_table(table), table
        )
    duckdb_projection._ensure_table(engine, "print_job")
    engine.execute(
        """
        INSERT INTO analytics_printer
        SELECT i, 1, TRUE, 'printer-' || i, 'moonraker' FROM range(1, ? + 1) r(i)
        """,
        [_PRINTERS],
    )
    engine.execute(
        """
        INSERT INTO analytics_collection
        SELECT i, 1, TRUE, 'collection-' || i, '/collection-' || i, NULL
        FROM range(1, 1001) r(i)
        """
    )
    engine.execute(
        """
        INSERT INTO analytics_model
        SELECT i, 1, TRUE, 'model-' || i, i % 1000 + 1, NULL FROM range(1, ? + 1) r(i)
        """,
        [_MODELS],
    )
    engine.execute(
        """
        INSERT INTO analytics_artifact
        SELECT i, 1, TRUE, i, 'gcode', 1048576 + i,
               TIMESTAMP '2026-01-01' + (i % 365) * INTERVAL 1 DAY
        FROM range(1, ? + 1) r(i)
        """,
        [_MODELS],
    )
    engine.execute(
        """
        INSERT INTO analytics_maintenance_event
        SELECT i, 1, TRUE, i % ? + 1, 'nozzle', TIMESTAMP '2026-01-01' + i * INTERVAL 1 DAY,
               NULL, NULL
        FROM range(1, 366) r(i)
        """,
        [_PRINTERS],
    )
    # Each printer runs one job at a time across the year. One print in twenty
    # fails and one in fifty is cancelled; a seventh has no recorded cost.
    engine.execute(
        """
        INSERT INTO print_job BY NAME
        SELECT i + 1 AS id, 1 AS revision, i % ? + 1 AS printer_id,
               'printer-' || (i % ? + 1) AS printer_name,
               TIMESTAMP '2026-01-01' + (i * 315) * INTERVAL 1 SECOND AS occurred_at,
               CASE WHEN i % 20 = 0 THEN 'failed' WHEN i % 50 = 1 THEN 'cancelled'
                    ELSE 'completed' END AS state,
               25.0 AS filament_g, CASE WHEN i % 7 = 0 THEN NULL ELSE 2.5 END AS cost,
               i % ? + 1 AS model_id,
               ['PLA', 'PETG', 'ABS', 'TPU'][i % 4 + 1] AS material_type,
               TIMESTAMP '2026-01-01' + (i * 315 - 3000) * INTERVAL 1 SECOND AS started_at,
               720 AS samples, 0 AS missed_samples, 215.0 AS nozzle_peak_c,
               210.0 AS nozzle_mean_c, 61.0 AS bed_peak_c, 60.0 AS bed_mean_c,
               1.5 AS nozzle_mean_deviation_c, 0.5 AS bed_mean_deviation_c,
               90 AS nozzle_heatup_seconds, 120 AS bed_heatup_seconds,
               'vault' AS source, i % ? + 1 AS file_id, i % ? + 1 AS gcode_revision_id,
               i % 40 + 1 AS spool_id, i % 8 + 1 AS spool_filament_id, 1 AS requested_by,
               TIMESTAMP '2026-01-01' + (i * 315 - 3600) * INTERVAL 1 SECOND AS created_at,
               TIMESTAMP '2026-01-01' + (i * 315) * INTERVAL 1 SECOND AS finished_at,
               TIMESTAMP '2026-01-01' + (i * 315) * INTERVAL 1 SECOND AS dispatch_ended_at,
               TRUE AS elapsed_known,
               3000 + i % 600 AS actual_duration_s, 24.0 AS filament_used_g,
               CASE WHEN i % 20 = 0 THEN 0.4 ELSE 1.0 END AS progress,
               1 + (i % 3 = 0)::INTEGER AS dispatch_attempts,
               'EUR' AS production_currency, 2.4 AS production_material_cost,
               0.5 AS production_machine_cost, 2.9 AS production_total_cost,
               FALSE AS production_cost_estimated, 3300 AS estimated_time_s,
               25.0 AS filament_weight_g, 0.2 AS layer_height_mm,
               0.4 AS nozzle_diameter_mm, 15.0 AS infill_percent, 2 AS wall_loops,
               FALSE AS support_material, 210.0 AS nozzle_temperature_c,
               60.0 AS bed_temperature_c, 'OrcaSlicer' AS slicer_name,
               '2.1.0' AS slicer_version, 'brand-' || i % 5 AS material_brand,
               'printer-' || (i % ? + 1) AS recorded_printer_name,
               20.0 AS production_material_per_kg, 'EUR' AS production_rate_currency,
               CASE WHEN i % 20 = 0 THEN 'adhesion' END AS failure_category
        FROM range(?) r(i)
        """,
        [
            _PRINTERS,
            _PRINTERS,
            _PRINTED_MODELS,
            _PRINTED_MODELS,
            _PRINTED_MODELS,
            _PRINTERS,
            _PRINTS,
        ],
    )
    engine.execute(
        """
        INSERT INTO analytics_print_telemetry_summary
        SELECT id, 1, TRUE, samples, missed_samples, nozzle_peak_c, nozzle_mean_c,
               bed_peak_c, bed_mean_c, NULL, NULL, nozzle_mean_deviation_c,
               bed_mean_deviation_c, nozzle_heatup_seconds, bed_heatup_seconds
        FROM print_job
        """
    )
    duckdb_projection._build_monthly(engine)
    duck_build_outcomes(engine)
    engine.execute("CREATE INDEX analytics_by_printer ON print_job (printer_id)")
    engine.execute("CREATE INDEX analytics_by_model ON print_job (model_id)")


def _granted_viewer(kind: MetricKind) -> MetricScope:
    """The widest non-administrator scope: every live Model and print is shared."""
    models = tuple(VisibleModel(i, i % 1000 + 1) for i in range(1, _MODELS + 1))
    if METRICS[kind].source is MetricSource.ARTIFACT:
        return VisibleArtifacts(models, tuple(range(1, _MODELS + 1)))
    jobs = tuple(
        VisiblePrint(
            i + 1, i % _PRINTED_MODELS + 1, i % _PRINTED_MODELS + 1, i % _PRINTERS + 1
        )
        for i in range(_PRINTS)
    )
    return VisiblePrints(models, jobs)


# Insight evidence asks for one cohort's series; the unfiltered daily series
# would hold a row per cohort and day, which no screen requests.
_COHORTS = {
    MetricKind.DURATION_ACCURACY: {
        "printer_id": 1,
        "spool_filament_id": 1,
        "slicer_name": "OrcaSlicer",
    },
    MetricKind.THERMAL_DEVIATION: {"printer_id": 1, "material_type": "PLA"},
}


def _request(
    kind: MetricKind, calendar: Calendar | None = None, **filters
) -> MetricRequest:
    grain = METRICS[kind].default_grain
    if calendar is None and grain is not None:
        calendar = Calendar(grain)
    return MetricRequest(
        kind,
        MetricFilters(start_at=_START, end_at=_CATALOG_END, **filters),
        calendar,
    )


def _total(rows: list[MetricRow], measure: str) -> float:
    total = 0.0
    for row in rows:
        measured = row.values[measure]
        assert isinstance(measured, Measurement)
        total += measured.value or 0
    return total


class TestDuckDBCatalogAtScale:
    """Statistics reads the catalog from DuckDB, so each interactive metric has
    the INTERACTIVE budget at the supported print volume (PRI-47, PRI-64)."""

    @pytest.fixture(scope="class")
    @classmethod
    def catalog_at_scale(cls, tmp_path_factory):
        path = tmp_path_factory.mktemp("catalog-scale") / "analytics.duckdb"
        with duckdb_projection.connect(path) as engine:
            _seed_catalog(engine)
        return DuckDBMetricReader(path)

    def test_counts_every_print_by_its_outcome(self, catalog_at_scale):
        rows = catalog_at_scale.read(_request(MetricKind.PRINT_OUTCOMES), AllFacts())

        assert sum(row.n for row in rows) == _PRINTS
        assert {name: _total(rows, name) for name in _OUTCOME_TOTALS} == _OUTCOME_TOTALS

    def test_counts_every_dispatch_with_its_retries(self, catalog_at_scale):
        rows = catalog_at_scale.read(_request(MetricKind.DISPATCH_RETRIES), AllFacts())

        assert len(rows) == _PRINTERS
        assert sum(row.n for row in rows) == _PRINTS
        assert _total(rows, "retries") == len(range(0, _PRINTS, 3))

    @pytest.mark.parametrize("kind", _INTERACTIVE, ids=str)
    def test_reads_interactive_metric_for_an_administrator(
        self, catalog_at_scale, kind
    ):
        request = _request(kind)

        def read():
            assert catalog_at_scale.read(request, AllFacts())

        elapsed = _p95(read)
        print(
            f"DuckDB catalog {kind} p95 ({_PRINTS} jobs, administrator): {elapsed:.3f}s"
        )
        assert elapsed < _BUDGET

    @pytest.mark.parametrize(
        "kind",
        [
            kind
            for kind in _INTERACTIVE
            if METRICS[kind].permission is not MetricPermission.SUPERUSER
        ],
        ids=str,
    )
    def test_reads_interactive_metric_for_a_granted_viewer(
        self, catalog_at_scale, kind
    ):
        request = _request(kind)
        scope = _granted_viewer(kind)

        def read():
            assert catalog_at_scale.read(request, scope)

        elapsed = _p95(read)
        print(
            f"DuckDB catalog {kind} p95 ({_PRINTS} jobs, granted viewer): {elapsed:.3f}s"
        )
        assert elapsed < _BUDGET

    @pytest.mark.parametrize("kind", _DAILY, ids=str)
    def test_reads_a_local_daily_series_for_a_year(self, catalog_at_scale, kind):
        request = _request(
            kind, Calendar(CalendarGrain.DAY, "Europe/Madrid"), **_COHORTS.get(kind, {})
        )

        def read():
            rows = catalog_at_scale.read(request, AllFacts())
            assert len({row.keys["bucket"] for row in rows}) >= 300

        elapsed = _p95(read)
        print(f"DuckDB catalog {kind} daily p95 ({_PRINTS} jobs): {elapsed:.3f}s")
        assert elapsed < _DAILY_BUDGETS.get(kind, _BUDGET)


class TestPrintHistoryAtScale:
    def test_prepares_more_models_than_one_statement_can_bind(self, db_session):
        root = build_collection(db_session, "Shared")
        versioned = build_model(db_session, collection=root)
        current = build_design_version(db_session, versioned).id
        build_library_at_scale(db_session, under=root, collections=1, models=3_000)
        model_ids = db_session.exec(
            select(Model.id).where(col(Model.collection_id).is_not(None))
        ).all()
        printer = build_printer(db_session)
        driver = db_session.connection().connection.driver_connection
        assert isinstance(driver, sqlite3.Connection)
        allowed = driver.setlimit(sqlite3.SQLITE_LIMIT_VARIABLE_NUMBER, 1_500)
        try:
            build_print_history_at_scale(
                db_session,
                model_ids=model_ids,
                printer_ids=[printer.id],
                prints=1,
                start=_START,
                spacing=timedelta(seconds=315),
            )
        finally:
            driver.setlimit(sqlite3.SQLITE_LIMIT_VARIABLE_NUMBER, allowed)

        artifacts = db_session.exec(
            select(Model.id, Model.active_design_version_id, File.design_version_id)
            .join(File, col(File.model_id) == Model.id)
            .where(col(Model.collection_id).is_not(None))
        ).all()
        assert len(artifacts) == len(model_ids) == 3_001
        assert all(active == used is not None for _, active, used in artifacts)
        assert (versioned.id, current, current) in artifacts


# The Statistics time series tab draws these four series for any signed-in user.
_STATISTICS_SERIES = (
    MetricKind.PRINT_OUTCOMES,
    MetricKind.SUCCESS_RATE,
    MetricKind.PRINT_COST,
    MetricKind.PRINT_FILAMENT_KG,
)
# Like the library reads, an HTTP budget carries the request and the
# transactional permission scope on top of the DuckDB query.
_SERIES_BUDGET = 0.5


class TestStatisticsSeriesThroughTheApi:
    """A reader sees 100,000 prints across a supported-size shared library."""

    @pytest.fixture
    def shared_history(
        self, db_session, reader, work_engine, monkeypatch, tmp_path
    ) -> dict[str, str]:
        headers, root = reader
        build_library_at_scale(
            db_session, under=root, collections=25_000, models=_MODELS
        )
        model_ids = db_session.exec(
            select(Model.id).where(col(Model.collection_id).is_not(None))
        ).all()
        printers = [build_printer(db_session) for _ in range(_PRINTERS)]
        build_print_history_at_scale(
            db_session,
            model_ids=model_ids,
            printer_ids=[printer.id for printer in printers],
            prints=_PRINTS,
            start=_START,
            spacing=timedelta(seconds=315),
        )
        monkeypatch.setitem(
            _overlay, "analytics_url", SecretStr("duckdb:///analytics.duckdb")
        )
        monkeypatch.setitem(_overlay, "data_root", tmp_path)
        nudge(JobKind.ANALYTICS_PROJECT)
        work_engine.drain()
        return headers

    def test_reads_each_daily_year_within_budget(self, client, shared_history):
        params = {
            "step": "day",
            "tz": "Europe/Madrid",
            "from": _START.isoformat(),
            "to": _CATALOG_END.isoformat(),
        }
        medians = {}
        for kind in _STATISTICS_SERIES:
            path = f"/api/v1/analytics/metrics/{kind}/series"

            def read(path=path):
                response = client.get(path, params=params, headers=shared_history)
                assert response.status_code == 200, response.text
                assert len(response.json()["rows"]) >= 365

            read()
            samples = []
            for _ in range(5):
                before = perf_counter()
                read()
                samples.append(perf_counter() - before)
            medians[kind] = median(samples)
            print(f"Statistics {kind} daily series median: {medians[kind]:.3f}s")
        outcomes = client.get(
            f"/api/v1/analytics/metrics/{MetricKind.PRINT_OUTCOMES}/series",
            params=params,
            headers=shared_history,
        ).json()["rows"]
        assert {
            name: sum(row["values"][name]["value"] or 0 for row in outcomes)
            for name in _OUTCOME_TOTALS
        } == _OUTCOME_TOTALS
        assert max(medians.values()) < _SERIES_BUDGET, medians
