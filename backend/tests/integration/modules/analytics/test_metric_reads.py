"""The catalog aggregates real projected facts without bypassing caller visibility."""

from datetime import UTC, date, datetime, timedelta

import pytest

from app.core.telemetry_sampling import TelemetryInterval
from app.db.models import FileType, PrinterRole, PrintJobState
from app.modules.analytics import metric_reads
from app.modules.analytics.duckdb_metrics import DuckDBMetricReader
from app.modules.analytics.duckdb_projection import (
    connect,
    project_print_jobs,
    rebuild_print_projection,
)
from app.modules.analytics.duckdb_state_rollups import STATE_ROLLUP_TABLE
from app.modules.analytics.metric_catalog import (
    METRICS,
    CalendarGrain,
    MetricKind,
    MetricPermission,
    supports_calendar,
)
from app.modules.analytics.metric_reads import (
    Calendar,
    Measurement,
    MetricFilters,
    MetricRequest,
    MetricRow,
    MetricScope,
    Rate,
    VisibleModel,
    VisiblePrint,
    VisiblePrints,
    WeekStart,
    read_metric,
)
from app.modules.analytics.monthly_prints import monthly_printer_totals
from app.modules.analytics.telemetry import (
    TelemetryPrinterState,
    TelemetrySample,
    append_duckdb,
)
from tests.factories.analytics import build_print_telemetry_summary

_MAR_29 = datetime(2026, 3, 29, tzinfo=UTC)
_AS_OF = datetime(2026, 3, 30, tzinfo=UTC)
_UTILIZATION_FILTERS = MetricFilters(
    start_at=_MAR_29, end_at=_MAR_29 + timedelta(seconds=5)
)


def _reading(printer, at, state):
    return TelemetrySample(
        printer.id, at, state, None, None, None, None, None, None, None
    )


class _DuckDBContractStore:
    def __init__(self, directory):
        self.path = directory / "metrics.duckdb"
        self.reader = DuckDBMetricReader(self.path)

    def publish(self, session, samples=()):
        rebuild_print_projection(session, self.path)
        if samples:
            append_duckdb(
                self.path, samples, None, interval=TelemetryInterval.SECONDS_5
            )


class TestPrinterUtilization:
    @pytest.mark.parametrize(
        ("state", "rate", "offline", "unknown"),
        [
            (
                TelemetryPrinterState.IDLE,
                Rate(0, 5, 1),
                Measurement(0, 0),
                Measurement(0, 0),
            ),
            (
                TelemetryPrinterState.PAUSED,
                Rate(0, 5, 1),
                Measurement(0, 0),
                Measurement(0, 0),
            ),
            (
                TelemetryPrinterState.OFFLINE,
                Rate(0, 0, 0),
                Measurement(5, 1),
                Measurement(0, 0),
            ),
            (None, Rate(0, 0, 0), Measurement(0, 0), Measurement(5, 1)),
        ],
    )
    def test_distinguishes_zero_utilization_from_no_available_time(
        self,
        metric_store,
        db_session,
        make_printer,
        make_user,
        state,
        rate,
        offline,
        unknown,
    ):
        admin = make_user(superuser=True)
        printer = make_printer()
        samples = (
            [
                TelemetrySample(
                    printer.id, _MAR_29, state, None, None, None, None, None, None, None
                )
            ]
            if state is not None
            else []
        )
        metric_store.publish(db_session, samples)

        [row] = read_metric(
            metric_store.reader,
            db_session,
            admin,
            MetricKind.PRINTER_UTILIZATION,
            _UTILIZATION_FILTERS,
        )
        assert row.keys == {"printer_id": printer.id}
        assert row.values["utilization"] == rate
        assert row.values["offline_seconds"] == offline
        assert row.values["unknown_seconds"] == unknown

    @pytest.mark.parametrize("hidden", ["ungranted", "revoked", "trashed"])
    def test_resolves_current_printer_visibility_before_aggregation(
        self,
        metric_store,
        db_session,
        make_printer,
        make_user,
        grant_printer_role,
        hidden,
    ):
        viewer = make_user(superuser=hidden == "trashed")
        allowed = make_printer()
        private = make_printer()
        grant_printer_role(viewer, allowed, PrinterRole.VIEW)
        grant = (
            grant_printer_role(viewer, private, PrinterRole.VIEW)
            if hidden == "revoked"
            else None
        )
        metric_store.publish(
            db_session,
            [
                TelemetrySample(
                    printer.id,
                    _MAR_29,
                    TelemetryPrinterState.PRINTING,
                    None,
                    None,
                    None,
                    None,
                    None,
                    None,
                    None,
                )
                for printer in (allowed, private)
            ],
        )
        if grant is not None:
            db_session.delete(grant)
        if hidden == "trashed":
            private.deleted_at = _MAR_29
        db_session.commit()

        rows = read_metric(
            metric_store.reader,
            db_session,
            viewer,
            MetricKind.PRINTER_UTILIZATION,
            _UTILIZATION_FILTERS,
        )
        assert [row.keys for row in rows] == [{"printer_id": allowed.id}]

    def test_excludes_trashed_maintenance_after_projection(
        self,
        metric_store,
        db_session,
        make_printer,
        make_user,
        make_printer_maintenance_window,
    ):
        admin = make_user(superuser=True)
        printer = make_printer()
        window = make_printer_maintenance_window(
            printer,
            starts_at=_MAR_29 - timedelta(seconds=1),
            ends_at=_AS_OF,
        )
        metric_store.publish(
            db_session,
            [
                TelemetrySample(
                    printer_id=printer.id,
                    sampled_at=_MAR_29,
                    state=TelemetryPrinterState.PRINTING,
                    print_job_id=None,
                    nozzle_c=None,
                    bed_c=None,
                    chamber_c=None,
                    progress=None,
                    fan=None,
                    speed=None,
                )
            ],
        )
        metric_args = (
            metric_store.reader,
            db_session,
            admin,
            MetricKind.PRINTER_UTILIZATION,
            _UTILIZATION_FILTERS,
        )
        [before] = read_metric(*metric_args)
        assert before.values["utilization"] == Rate(0, 0, 0)

        window.deleted_at = _AS_OF
        db_session.commit()
        metric_store.publish(db_session)

        [after] = read_metric(*metric_args)
        assert after.values["utilization"] == Rate(5, 5, 1)

    @pytest.mark.parametrize("rolled_up", [True, False], ids=["rollups", "ledger"])
    def test_all_history_starts_at_the_first_observation(
        self,
        metric_store,
        db_session,
        make_printer,
        make_user,
        monkeypatch,
        rolled_up,
    ):
        admin = make_user(superuser=True)
        printer = make_printer()
        metric_store.publish(
            db_session,
            [
                _reading(printer, _MAR_29, TelemetryPrinterState.PRINTING),
                _reading(
                    printer, _MAR_29 + timedelta(seconds=5), TelemetryPrinterState.IDLE
                ),
            ],
        )
        if not rolled_up:
            with connect(metric_store.path) as stored:
                stored.execute(f"DROP TABLE {STATE_ROLLUP_TABLE}")
        monkeypatch.setattr(
            metric_reads, "utcnow", lambda: _MAR_29 + timedelta(seconds=30)
        )

        [row] = read_metric(
            metric_store.reader,
            db_session,
            admin,
            MetricKind.PRINTER_UTILIZATION,
        )

        assert row.keys == {"printer_id": printer.id}
        assert row.values["utilization"] == Rate(5, 10, 2)
        assert row.values["unknown_seconds"] == Measurement(20, 1)

    def test_all_history_ignores_the_past_of_an_unseen_printer(
        self,
        metric_store,
        db_session,
        make_printer,
        make_user,
        grant_printer_role,
        monkeypatch,
    ):
        viewer = make_user(superuser=False)
        allowed, private = make_printer(), make_printer()
        grant_printer_role(viewer, allowed, PrinterRole.VIEW)
        metric_store.publish(
            db_session,
            [
                _reading(
                    private,
                    _MAR_29 - timedelta(hours=3),
                    TelemetryPrinterState.PRINTING,
                ),
                _reading(allowed, _MAR_29, TelemetryPrinterState.PRINTING),
            ],
        )
        monkeypatch.setattr(
            metric_reads, "utcnow", lambda: _MAR_29 + timedelta(seconds=5)
        )

        [row] = read_metric(
            metric_store.reader, db_session, viewer, MetricKind.PRINTER_UTILIZATION
        )

        assert row.keys == {"printer_id": allowed.id}
        assert row.values["unknown_seconds"] == Measurement(0, 0)

    def test_all_history_without_telemetry_has_no_rows(
        self, metric_store, db_session, make_printer, make_user
    ):
        admin = make_user(superuser=True)
        make_printer()
        metric_store.publish(db_session)

        assert (
            read_metric(
                metric_store.reader, db_session, admin, MetricKind.PRINTER_UTILIZATION
            )
            == []
        )

    def test_refuses_an_open_period_that_starts_in_the_future(
        self, metric_store, db_session, make_printer, make_user, monkeypatch
    ):
        admin = make_user(superuser=True)
        make_printer()
        metric_store.publish(db_session)
        monkeypatch.setattr(metric_reads, "utcnow", lambda: _MAR_29)

        with pytest.raises(ValueError, match="start must precede its end"):
            read_metric(
                metric_store.reader,
                db_session,
                admin,
                MetricKind.PRINTER_UTILIZATION,
                MetricFilters(start_at=_AS_OF),
            )


@pytest.fixture(params=[_DuckDBContractStore], ids=["duckdb"])
def metric_store(request, tmp_path):
    """Add an adapter with publish() and a MetricReader to run the same contract."""
    return request.param(tmp_path)


@pytest.fixture
def catalog_vault(
    db_session,
    make_collection,
    make_model,
    make_file,
    make_printer,
    make_print_job,
    make_printer_maintenance_log,
    make_user,
    grant_role,
    metric_store,
):
    collection = make_collection()
    model = make_model(collection=collection)
    unprinted = make_model(collection=collection)
    artifact = make_file(
        model,
        file_type=FileType.GCODE,
        size_bytes=100,
        uploaded_at=_MAR_29 + timedelta(hours=22),
        metadata={
            "filament_weight_g": 100,
            "estimated_time_s": 3600,
            "slicer_name": "OrcaSlicer",
            "material_type": "PLA",
            "material_brand": "Acme",
        },
    )
    printer = make_printer()
    first = make_print_job(
        artifact,
        printer=printer,
        state=PrintJobState.COMPLETED,
        created_at=_MAR_29 - timedelta(minutes=31),
        started_at=_MAR_29 - timedelta(minutes=30),
        finished_at=_MAR_29 + timedelta(minutes=30),
        actual_duration_s=3600,
        filament_used_g=0,
        filament_g_effective=0,
        cost=0,
        dispatch_attempts=1,
        spool_id=7,
        spool_filament_id=17,
    )
    make_print_job(
        artifact,
        printer=printer,
        state=PrintJobState.COMPLETED,
        created_at=_MAR_29 + timedelta(hours=19, minutes=57),
        started_at=_MAR_29 + timedelta(hours=19, minutes=59),
        finished_at=_MAR_29 + timedelta(hours=21, minutes=59),
        actual_duration_s=7200,
        filament_used_g=200,
        filament_g_effective=200,
        cost=4,
        dispatch_attempts=3,
        spool_id=7,
        spool_filament_id=17,
    )
    rates = {"currency": "USD", "material_per_kg": 20}
    make_print_job(
        artifact,
        printer=printer,
        state=PrintJobState.FAILED,
        finished_at=_MAR_29 - timedelta(minutes=90),
        filament_used_g=20,
        production_rates=rates,
    )
    make_print_job(
        artifact,
        printer=printer,
        state=PrintJobState.FAILED,
        finished_at=_MAR_29 + timedelta(hours=22),
        progress=0.5,
        production_rates=rates,
    )
    make_print_job(
        artifact,
        printer=printer,
        state=PrintJobState.CANCELLED,
        finished_at=_MAR_29 + timedelta(hours=22, minutes=5),
        filament_used_g=500,
        cost=50,
    )
    make_printer_maintenance_log(printer, performed_at=_MAR_29)
    make_printer_maintenance_log(printer, performed_at=_MAR_29 - timedelta(days=1))
    summary = build_print_telemetry_summary(db_session, first)
    summary.nozzle_mean_deviation_c = 4
    summary.nozzle_heatup_seconds = 30
    viewer = make_user(superuser=False)
    grant = grant_role(viewer, collection)
    admin = make_user(superuser=True)
    db_session.commit()
    samples = [
        TelemetrySample(
            printer.id,
            _MAR_29 + timedelta(seconds=index * 5),
            TelemetryPrinterState.PRINTING,
            first.id,
            nozzle,
            None,
            None,
            None,
            None,
            None,
        )
        for index, nozzle in enumerate((190, 210, None))
    ]
    metric_store.publish(db_session, samples)
    return (
        metric_store.reader,
        admin,
        viewer,
        grant,
        printer,
        model,
        unprinted,
        artifact,
        first,
    )


@pytest.fixture
def query(db_session, catalog_vault):
    reader, admin, *_ = catalog_vault

    def read(kind, filters=MetricFilters(), *, user=admin, calendar=None):
        return read_metric(reader, db_session, user, kind, filters, calendar=calendar)

    return read


class _RecordingReader:
    def __init__(self, rows: list[MetricRow]) -> None:
        self.rows = rows
        self.calls: list[tuple[MetricRequest, MetricScope]] = []

    def read(self, request: MetricRequest, scope: MetricScope) -> list[MetricRow]:
        self.calls.append((request, scope))
        return self.rows


class TestGrantedScope:
    """A non-administrator's visible rows reach DuckDB as registered columns."""

    def test_matches_nullable_scope_columns_exactly(
        self, db_session, make_model, make_file, make_printer, make_print_job, tmp_path
    ):
        model = make_model()
        artifact = make_file(model)
        printer, moved_to = make_printer(), make_printer()
        manual, printed, moved = (
            make_print_job(artifact, printer=job_printer, state=PrintJobState.COMPLETED)
            for job_printer in (None, printer, printer)
        )
        store = _DuckDBContractStore(tmp_path)
        store.publish(db_session)
        # The scope says the last job now belongs to another printer, so its
        # projected row is stale and stays hidden.
        scope = VisiblePrints(
            (VisibleModel(model.id, None),),
            tuple(
                VisiblePrint(job.id, model.id, artifact.id, job_printer)
                for job, job_printer in (
                    (manual, None),
                    (printed, printer.id),
                    (moved, moved_to.id),
                )
            ),
        )

        [row] = store.reader.read(
            MetricRequest(MetricKind.COLLECTION_TOTALS, MetricFilters(), None), scope
        )

        assert row.keys == {"collection_id": None}
        assert row.values["completed"] == Measurement(2, 2)


_VIEWER_METRICS = [
    kind
    for kind, definition in METRICS.items()
    if definition.permission
    in (MetricPermission.COLLECTION_VIEW, MetricPermission.COLLECTION_AND_PRINTER_VIEW)
]


class TestSettledScope:
    """With nothing pending, current grants select the same facts by collection."""

    @pytest.mark.parametrize("kind", _VIEWER_METRICS, ids=str)
    def test_matches_the_print_by_print_scope(
        self,
        db_session,
        catalog_vault,
        make_collection,
        make_model,
        make_file,
        make_print_job,
        metric_store,
        kind,
    ):
        reader, _, viewer, _, printer, *_ = catalog_vault
        hidden = make_file(make_model(collection=make_collection("Hidden")))
        make_print_job(
            hidden,
            printer=printer,
            state=PrintJobState.COMPLETED,
            finished_at=_MAR_29 + timedelta(hours=1),
            cost=7,
        )
        metric_store.publish(db_session)
        filters = MetricFilters(end_at=_AS_OF)

        def read(settled):
            return read_metric(
                reader, db_session, viewer, kind, filters, settled=settled
            )

        assert read(settled=True) == read(settled=False)

    def test_revoking_a_grant_hides_its_collection_at_once(
        self, db_session, catalog_vault
    ):
        reader, _, viewer, grant, *_ = catalog_vault
        db_session.delete(grant)
        db_session.commit()

        [row] = read_metric(
            reader, db_session, viewer, MetricKind.PRINT_COST, settled=True
        )

        assert row.values["total_cost"] == Measurement(None, 0)


class TestMetricReads:
    def test_catalog_declares_each_kind(self):
        assert set(METRICS) == set(MetricKind)

    def test_monthly_catalog_matches_the_utc_reference(self, query, db_session):
        result = query(MetricKind.MONTHLY_PRINTER_TOTALS)
        reference = monthly_printer_totals(db_session)
        assert [
            (
                r.keys["bucket"],
                r.keys["printer_id"],
                r.keys["printer_name"],
                r.n,
                r.values["completed"].value,
                r.values["failed"].value,
                r.values["cancelled"].value,
                r.values["filament_g"],
                r.values["total_cost"],
            )
            for r in result
        ] == [
            (
                r.month,
                r.printer_id,
                r.printer_name,
                r.completed + r.failed + r.cancelled,
                r.completed,
                r.failed,
                r.cancelled,
                Measurement(r.filament_g, r.known_filament),
                Measurement(r.total_cost, r.known_cost),
            )
            for r in reference
        ]

    @pytest.mark.parametrize(
        ("kind", "value", "expected"),
        [
            (MetricKind.SUCCESS_RATE, "success_rate", Rate(2, 4, 4)),
            (MetricKind.PRINT_HOURS, "print_hours", Measurement(3, 2)),
            (MetricKind.PRINT_FILAMENT_KG, "filament_kg", Measurement(0.2, 2)),
            (MetricKind.PRINT_COST, "total_cost", Measurement(4, 2)),
            (MetricKind.COST_PER_COMPLETED_PRINT, "cost_per_print", Rate(4, 2, 2)),
            (MetricKind.FAILED_WASTE, "measured_grams", Measurement(20, 1)),
            (MetricKind.FAILED_WASTE, "estimated_grams", Measurement(50, 1)),
            (MetricKind.FAILED_WASTE, "recorded_cost", Measurement(0.4, 1)),
            (MetricKind.FAILED_WASTE, "estimated_cost", Measurement(1, 1)),
            (MetricKind.DURATION_ACCURACY, "p50", Measurement(1.5, 2)),
            (MetricKind.DURATION_ACCURACY, "p90", Measurement(1.9, 2)),
            (MetricKind.FILAMENT_ACCURACY, "actual_to_estimated", Rate(200, 200, 2)),
            (MetricKind.QUEUE_WAIT, "p50_seconds", Measurement(90, 2)),
            (MetricKind.QUEUE_WAIT, "p95_seconds", Measurement(117, 2)),
            (MetricKind.DISPATCH_RETRIES, "retries", Measurement(2, 2)),
            (MetricKind.BETWEEN_FAILURES, "mean_prints", Measurement(2, 1)),
            (MetricKind.BETWEEN_FAILURES, "mean_hours", Measurement(3, 1)),
            (MetricKind.SINCE_MAINTENANCE, "elapsed_hours", Measurement(24, 1)),
            (MetricKind.SINCE_MAINTENANCE, "print_hours", Measurement(3, 2)),
            (MetricKind.TOP_MODELS, "completed", Measurement(2, 1)),
            (MetricKind.REPRINT_RATE, "reprint_rate", Rate(1, 1, 1)),
            (MetricKind.PRINTED_REVISIONS, "revisions", Measurement(1, 2)),
            (MetricKind.COLLECTION_TOTALS, "total_cost", Measurement(4, 2)),
            (MetricKind.LIBRARY_GROWTH, "artifacts", Measurement(1, 1)),
            (MetricKind.LIBRARY_GROWTH, "bytes", Measurement(100, 1)),
            (MetricKind.MATERIAL_CONSUMPTION, "filament_kg", Measurement(0.2, 2)),
            (MetricKind.EFFECTIVE_COST_PER_KG, "cost_per_kg", Rate(4, 0.2, 1)),
            (MetricKind.SPOOL_CONSUMPTION, "filament_kg", Measurement(0.2, 2)),
            (MetricKind.THERMAL_STABILITY, "stddev_c", Measurement(10, 2)),
            (MetricKind.THERMAL_DEVIATION, "mean_deviation_c", Measurement(4, 1)),
            (MetricKind.HEATUP_TIME, "mean_seconds", Measurement(30, 1)),
        ],
        ids=lambda parameter: str(parameter) if isinstance(parameter, str) else None,
    )
    def test_metric_measures_its_observed_population(
        self, query, kind, value, expected
    ):
        rows = query(kind, MetricFilters(end_at=_AS_OF))
        # Nozzle has readings. Other sensors in summary rows have no observation.
        [observed] = [row.values[value] for row in rows if row.values[value].n]
        if isinstance(expected, Rate):
            assert observed == expected
            assert observed.value == pytest.approx(
                expected.numerator / expected.denominator
            )
        else:
            assert observed.n == expected.n
            assert observed.value == pytest.approx(expected.value)

    @pytest.mark.parametrize(
        ("calendar", "expected"),
        [
            (
                Calendar(CalendarGrain.DAY, "Europe/Madrid"),
                [
                    (date(2026, 3, 28), 0, 1, 0),
                    (date(2026, 3, 29), 2, 0, 0),
                    (date(2026, 3, 30), 0, 1, 1),
                ],
            ),
            (
                Calendar(CalendarGrain.WEEK, "Europe/Madrid", WeekStart.SUNDAY),
                [
                    (date(2026, 3, 22), 0, 1, 0),
                    (date(2026, 3, 29), 2, 1, 1),
                ],
            ),
            (
                Calendar(CalendarGrain.MONTH, "Asia/Kathmandu"),
                [(date(2026, 3, 1), 2, 2, 1)],
            ),
        ],
    )
    def test_outcome_buckets_follow_the_local_calendar(self, query, calendar, expected):
        assert [
            (
                r.keys["bucket"],
                *(r.values[key].value for key in ("completed", "failed", "cancelled")),
            )
            for r in query(MetricKind.PRINT_OUTCOMES, calendar=calendar)
        ] == expected

    @pytest.mark.parametrize(
        "kind", [kind for kind in MetricKind if supports_calendar(kind)], ids=str
    )
    def test_each_calendar_metric_reads_a_daily_series(self, query, kind):
        rows = query(
            kind,
            MetricFilters(start_at=_MAR_29 - timedelta(days=2), end_at=_AS_OF),
            calendar=Calendar(CalendarGrain.DAY, "Europe/Madrid"),
        )

        assert rows
        assert all(isinstance(row.keys["bucket"], date) for row in rows)

    def test_thermal_deviation_buckets_follow_the_local_calendar(self, query):
        # The summarized print finished at 00:30 UTC on 29 March, which is
        # still 28 March in Honolulu.
        rows = query(
            MetricKind.THERMAL_DEVIATION,
            MetricFilters(end_at=_AS_OF),
            calendar=Calendar(CalendarGrain.DAY, "Pacific/Honolulu"),
        )

        assert [
            (row.keys["bucket"], row.values["mean_deviation_c"])
            for row in rows
            if row.keys["sensor"] == "nozzle"
        ] == [(date(2026, 3, 28), Measurement(4, 1))]

    def test_combines_all_print_filters(self, query, catalog_vault):
        _, _, _, _, printer, model, *_ = catalog_vault
        filters = MetricFilters(
            start_at=_MAR_29 + timedelta(minutes=30),
            end_at=_MAR_29 + timedelta(hours=21, minutes=59),
            printer_id=printer.id,
            collection_id=model.collection_id,
            material_type="PLA",
            model_id=model.id,
        )
        [result] = query(MetricKind.PRINT_COST, filters)
        assert result.values["total_cost"] == Measurement(0, 1)

    def test_unknown_cost_preserves_an_empty_sample(self, query):
        [row] = query(MetricKind.PRINT_COST, MetricFilters(material_type="ABS"))
        assert row.values["total_cost"] == Measurement(None, 0)

    def test_empty_rate_has_no_value(self, query):
        [row] = query(MetricKind.SUCCESS_RATE, MetricFilters(material_type="ABS"))
        rate = row.values["success_rate"]
        assert rate == Rate(0, 0, 0)
        assert rate.value is None

    def test_refuses_a_filter_without_a_source_dimension(self, query):
        with pytest.raises(ValueError, match="does not support printer_id"):
            query(MetricKind.LIBRARY_GROWTH, MetricFilters(printer_id=1))

    def test_refuses_calendar_on_an_unsupported_metric(self, query):
        with pytest.raises(ValueError, match="has no calendar"):
            query(MetricKind.DISPATCH_RETRIES, calendar=Calendar(CalendarGrain.DAY))

    @pytest.mark.parametrize(
        ("spool_filament_id", "slicer_name", "samples"),
        [(17, "OrcaSlicer", 2), (18, "OrcaSlicer", 0), (17, "PrusaSlicer", 0)],
    )
    def test_selects_duration_series_for_the_exact_cohort(
        self, query, spool_filament_id, slicer_name, samples
    ):
        rows = query(
            MetricKind.DURATION_ACCURACY,
            MetricFilters(spool_filament_id=spool_filament_id, slicer_name=slicer_name),
            calendar=Calendar(CalendarGrain.DAY),
        )

        assert sum(row.values["p50"].n for row in rows) == samples

    @pytest.mark.parametrize("kind", list(MetricKind), ids=str)
    def test_every_metric_answers_for_all_history(self, query, kind):
        assert query(kind)

    def test_maintenance_without_an_end_counts_until_now(self, query, monkeypatch):
        monkeypatch.setattr(metric_reads, "utcnow", lambda: _AS_OF)

        [row] = query(MetricKind.SINCE_MAINTENANCE)

        assert row.values["elapsed_hours"] == Measurement(24, 1)
        assert row.values["print_hours"] == Measurement(3, 2)

    def test_maintenance_answers_for_one_printer(
        self,
        query,
        catalog_vault,
        metric_store,
        db_session,
        make_printer,
        make_printer_maintenance_log,
    ):
        printer = catalog_vault[4]
        make_printer_maintenance_log(make_printer("Other"), performed_at=_MAR_29)
        metric_store.publish(db_session)

        [row] = query(
            MetricKind.SINCE_MAINTENANCE,
            MetricFilters(
                start_at=_MAR_29 - timedelta(days=2),
                end_at=_AS_OF,
                printer_id=printer.id,
            ),
        )

        assert row.keys["printer_id"] == printer.id
        assert row.values["elapsed_hours"] == Measurement(24, 1)
        assert row.values["print_hours"] == Measurement(3, 2)

    def test_refuses_fleet_metric_for_non_admin(self, query, catalog_vault):
        with pytest.raises(PermissionError, match="superuser"):
            query(MetricKind.QUEUE_WAIT, user=catalog_vault[2])

    def test_excludes_revoked_collections_before_projection_refresh(
        self, query, catalog_vault, db_session
    ):
        _, _, viewer, grant, *_ = catalog_vault
        assert query(MetricKind.SUCCESS_RATE, user=viewer)[0].n == 5
        db_session.delete(grant)
        db_session.commit()

        assert query(MetricKind.SUCCESS_RATE, user=viewer)[0].n == 0

    def test_uses_current_collection_to_group_prints(
        self, query, catalog_vault, db_session, make_collection, grant_role
    ):
        _, _, viewer, _, _, model, *_ = catalog_vault
        destination = make_collection("Destination")
        grant_role(viewer, destination)
        model.collection_id = destination.id
        db_session.commit()

        [row] = query(MetricKind.COLLECTION_TOTALS, user=viewer)
        assert row.keys == {"collection_id": destination.id}

    def test_excludes_trashed_artifacts_before_projection_refresh(
        self, query, catalog_vault, db_session
    ):
        _, _, viewer, _, _, _, _, artifact, _ = catalog_vault
        assert query(MetricKind.LIBRARY_GROWTH, user=viewer)[0].n == 1
        artifact.deleted_at = _AS_OF.replace(tzinfo=None)
        db_session.commit()

        assert query(MetricKind.LIBRARY_GROWTH, user=viewer) == []

    def test_thermal_samples_require_printer_access(
        self, query, catalog_vault, grant_printer_role
    ):
        _, _, viewer, _, printer, *_ = catalog_vault
        assert query(MetricKind.THERMAL_STABILITY, user=viewer) == []
        grant_printer_role(viewer, printer)

        [row] = query(MetricKind.THERMAL_STABILITY, user=viewer)
        assert row.values["stddev_c"] == Measurement(10, 2)

    def test_lists_only_unprinted_models(self, query, catalog_vault):
        unprinted = catalog_vault[6]
        [row] = query(MetricKind.UNPRINTED_MODELS)
        assert row.keys == {"model_id": unprinted.id}

    def test_excludes_trashed_jobs_before_projection_refresh(
        self, query, catalog_vault, db_session
    ):
        _, _, viewer, _, _, _, _, _, job = catalog_vault
        job.deleted_at = _AS_OF.replace(tzinfo=None)
        db_session.commit()

        [row] = query(MetricKind.SUCCESS_RATE, user=viewer)
        assert row.values["success_rate"] == Rate(1, 3, 3)

    def test_local_month_rolls_over_at_fractional_offset(
        self,
        db_session,
        make_model,
        make_file,
        make_print_job,
        make_user,
        metric_store,
    ):
        artifact = make_file(make_model())
        for minute in (14, 15):
            make_print_job(
                artifact,
                state=PrintJobState.COMPLETED,
                finished_at=datetime(2026, 3, 31, 18, minute),
            )
        actor = make_user(superuser=True)
        metric_store.publish(db_session)

        rows = read_metric(
            metric_store.reader,
            db_session,
            actor,
            MetricKind.PRINT_OUTCOMES,
            calendar=Calendar(CalendarGrain.MONTH, "Asia/Kathmandu"),
        )
        assert [
            (row.keys["bucket"], row.values["completed"].value) for row in rows
        ] == [
            (date(2026, 3, 1), 1),
            (date(2026, 4, 1), 1),
        ]

    def test_thermal_stability_is_empty_before_any_samples(
        self,
        db_session,
        make_user,
        metric_store,
    ):
        actor = make_user(superuser=True)
        metric_store.publish(db_session)

        assert (
            read_metric(
                metric_store.reader, db_session, actor, MetricKind.THERMAL_STABILITY
            )
            == []
        )

    def test_local_day_keeps_both_occurrences_of_the_repeated_hour(
        self,
        db_session,
        make_model,
        make_file,
        make_print_job,
        make_user,
        metric_store,
    ):
        artifact = make_file(make_model())
        for hour in (0, 1, 23):
            make_print_job(
                artifact,
                state=PrintJobState.COMPLETED,
                finished_at=datetime(2026, 10, 25, hour, 15),
            )
        actor = make_user(superuser=True)
        metric_store.publish(db_session)

        rows = read_metric(
            metric_store.reader,
            db_session,
            actor,
            MetricKind.PRINT_OUTCOMES,
            calendar=Calendar(CalendarGrain.DAY, "Europe/Madrid"),
        )
        assert [
            (row.keys["bucket"], row.values["completed"].value) for row in rows
        ] == [
            (date(2026, 10, 25), 2),
            (date(2026, 10, 26), 1),
        ]

    def test_catalog_resolves_authorization_before_calling_the_port(
        self,
        db_session,
        make_collection,
        make_model,
        make_file,
        make_print_job,
        make_user,
        grant_role,
    ):
        visible = make_collection("Visible")
        model = make_model(collection=visible)
        artifact = make_file(model)
        job = make_print_job(artifact, state=PrintJobState.COMPLETED)
        hidden = make_collection("Private")
        make_print_job(
            make_file(make_model(collection=hidden)), state=PrintJobState.COMPLETED
        )
        viewer = make_user(superuser=False)
        grant_role(viewer, visible)
        reader = _RecordingReader([MetricRow({}, 1, {"success_rate": Rate(1, 1, 1)})])

        read_metric(reader, db_session, viewer, MetricKind.SUCCESS_RATE)

        assert reader.calls == [
            (
                MetricRequest(MetricKind.SUCCESS_RATE, MetricFilters(), None),
                VisiblePrints(
                    (VisibleModel(model.id, visible.id),),
                    (VisiblePrint(job.id, model.id, artifact.id, None),),
                ),
            )
        ]

    def test_catalog_rejects_an_adapter_result_without_rate_components(
        self, db_session, make_user
    ):
        operator = make_user(superuser=True)
        reader = _RecordingReader(
            [MetricRow({}, 1, {"success_rate": Measurement(1, 1)})]
        )

        with pytest.raises(ValueError, match="wrong value shape for success_rate"):
            read_metric(reader, db_session, operator, MetricKind.SUCCESS_RATE)

    def test_monthly_measurements_round_half_even(
        self,
        db_session,
        make_model,
        make_file,
        make_print_job,
        make_user,
        metric_store,
    ):
        make_print_job(
            make_file(make_model()),
            state=PrintJobState.COMPLETED,
            finished_at=_MAR_29,
            cost=0.03125,
            filament_g_effective=10.125,
        )
        actor = make_user(superuser=True)
        metric_store.publish(db_session)

        [row] = read_metric(
            metric_store.reader, db_session, actor, MetricKind.MONTHLY_PRINTER_TOTALS
        )

        assert (row.values["filament_g"], row.values["total_cost"]) == (
            Measurement(10.12, 1),
            Measurement(0.0312, 1),
        )


class TestObservedDuration:
    """An observed start and finish outrank the slicer's estimate."""

    @pytest.fixture
    def read(
        self,
        db_session,
        make_model,
        make_file,
        make_print_job,
        make_printer,
        make_printer_maintenance_log,
        make_user,
        metric_store,
    ):
        admin = make_user(superuser=True)
        printer = make_printer()
        file = make_file(
            make_model(), file_type=FileType.GCODE, metadata={"estimated_time_s": 120}
        )

        def after(kind, *prints):
            make_printer_maintenance_log(printer, performed_at=_MAR_29)
            for overrides in prints:
                make_print_job(
                    file,
                    printer=printer,
                    **{
                        "state": PrintJobState.COMPLETED,
                        "finished_at": _MAR_29 + timedelta(hours=1),
                        **overrides,
                    },
                )
            metric_store.publish(db_session)
            [row] = read_metric(
                metric_store.reader,
                db_session,
                admin,
                kind,
                MetricFilters(end_at=_AS_OF),
            )
            return row.values

        return after

    @pytest.mark.parametrize(
        ("overrides", "seconds"),
        [
            pytest.param(
                {"started_at": _MAR_29 + timedelta(minutes=59, seconds=22)},
                38,
                id="observed",
            ),
            pytest.param(
                {
                    "started_at": _MAR_29 + timedelta(minutes=59, seconds=22),
                    "actual_duration_s": 30,
                },
                30,
                id="recorded",
            ),
            pytest.param(
                {"started_at": _MAR_29 + timedelta(minutes=59, seconds=59.6)},
                0,
                id="under-a-second",
            ),
            pytest.param(
                {"started_at": _MAR_29, "actual_duration_s": 0}, 0, id="recorded-zero"
            ),
            pytest.param({}, 120, id="no-start"),
            pytest.param(
                {
                    "started_at": _MAR_29 - timedelta(hours=48),
                    "start_time_known": False,
                },
                120,
                id="first-seen-under-way",
            ),
            pytest.param(
                {
                    "started_at": _MAR_29 - timedelta(hours=48),
                    "finish_time_known": False,
                },
                120,
                id="end-heard-late",
            ),
            pytest.param(
                {"started_at": _MAR_29 + timedelta(hours=1)}, 120, id="instant"
            ),
            pytest.param(
                {"started_at": _MAR_29 + timedelta(hours=2)}, 120, id="reversed"
            ),
        ],
    )
    @pytest.mark.parametrize(
        "kind", [MetricKind.PRINT_HOURS, MetricKind.COLLECTION_TOTALS], ids=str
    )
    def test_print_hours_prefer_evidence_to_the_estimate(
        self, read, kind, overrides, seconds
    ):
        hours = read(kind, overrides)["print_hours"]

        assert hours.value * 3600 == pytest.approx(seconds)
        assert hours.n == 1

    def test_maintenance_counts_an_observed_print(self, read):
        values = read(
            MetricKind.SINCE_MAINTENANCE,
            {"started_at": _MAR_29 + timedelta(minutes=30)},
        )

        assert values["print_hours"] == Measurement(0.5, 1)

    def test_failure_intervals_count_an_observed_print(self, read):
        values = read(
            MetricKind.BETWEEN_FAILURES,
            {"state": PrintJobState.FAILED, "finished_at": _MAR_29},
            {"started_at": _MAR_29 + timedelta(minutes=30)},
            {
                "state": PrintJobState.FAILED,
                "finished_at": _MAR_29 + timedelta(hours=2),
            },
        )

        assert values["mean_hours"] == Measurement(0.5, 1)


class TestDispatchRetries:
    """A dispatch the printer refused leaves retries behind but no print."""

    @pytest.fixture
    def refused(
        self,
        db_session,
        make_model,
        make_file,
        make_print_job,
        make_printer,
        make_user,
        metric_store,
    ):
        admin = make_user(superuser=True)
        printer = make_printer()
        job = make_print_job(
            make_file(make_model(), file_type=FileType.GCODE),
            printer=printer,
            state=PrintJobState.FAILED,
            dispatch_attempts=3,
            start_requested_at=None,
            error="bambu_commands_unauthorized",
            finished_at=_MAR_29,
        )
        metric_store.publish(db_session)

        def read(kind, filters=MetricFilters(end_at=_AS_OF)):
            return read_metric(metric_store.reader, db_session, admin, kind, filters)

        return read, printer, job

    def test_counts_retries_of_a_job_that_never_started(self, refused):
        read, printer, _ = refused

        [row] = read(MetricKind.DISPATCH_RETRIES)

        assert row.keys == {"printer_id": printer.id}
        assert row.values["retries"] == Measurement(2, 1)

    @pytest.mark.parametrize(
        ("filters", "found"),
        [
            pytest.param(MetricFilters(start_at=_MAR_29, end_at=_AS_OF), 1, id="from"),
            pytest.param(MetricFilters(end_at=_MAR_29), 0, id="until"),
            pytest.param(
                MetricFilters(start_at=_MAR_29 + timedelta(seconds=1)), 0, id="after"
            ),
        ],
    )
    def test_dates_a_refused_dispatch_by_its_end(self, refused, filters, found):
        read, *_ = refused

        assert len(read(MetricKind.DISPATCH_RETRIES, filters)) == found

    def test_a_refused_dispatch_is_not_a_failed_print(self, refused):
        read, *_ = refused

        assert read(MetricKind.PRINT_OUTCOMES) == []
        assert read(MetricKind.FAILURES_BY_CATEGORY) == []
        [rate] = read(MetricKind.SUCCESS_RATE)
        assert rate.values["success_rate"] == Rate(0, 0, 0)

    def test_drops_a_trashed_dispatch(self, refused, db_session, metric_store):
        read, _, job = refused
        job.deleted_at = _AS_OF.replace(tzinfo=None)
        db_session.commit()
        metric_store.publish(db_session)

        assert read(MetricKind.DISPATCH_RETRIES) == []

    def test_a_retried_job_counts_once_under_its_last_printer(
        self, refused, db_session, metric_store, make_printer
    ):
        read, _, job = refused
        last = make_printer("Last destination")
        job.printer_id = last.id
        job.dispatch_attempts = 5
        job.finished_at = _MAR_29.replace(tzinfo=None) + timedelta(hours=1)
        db_session.commit()

        project_print_jobs(db_session, metric_store.path)
        db_session.commit()

        [row] = read(MetricKind.DISPATCH_RETRIES)
        assert row.keys == {"printer_id": last.id}
        assert row.values["retries"] == Measurement(4, 1)
        assert read(MetricKind.PRINT_OUTCOMES) == []

    def test_a_print_that_needed_retries_stays_one_print(
        self, refused, db_session, metric_store
    ):
        read, printer, job = refused
        job.state = PrintJobState.COMPLETED
        job.dispatch_attempts = 4
        job.started_at = _MAR_29.replace(tzinfo=None) - timedelta(minutes=30)
        db_session.commit()

        project_print_jobs(db_session, metric_store.path)
        db_session.commit()

        [retries] = read(MetricKind.DISPATCH_RETRIES)
        [outcome] = read(MetricKind.PRINT_OUTCOMES)
        assert retries.keys == {"printer_id": printer.id}
        assert retries.values["retries"] == Measurement(3, 1)
        assert outcome.n == 1
        assert outcome.values["completed"] == Measurement(1, 1)
