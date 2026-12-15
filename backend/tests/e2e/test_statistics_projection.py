"""Committed Statistics facts through the shipped worker and embedded DuckDB."""

from datetime import UTC, datetime, timedelta
from hashlib import sha256

import pytest
from pydantic import SecretStr
from sqlmodel import col, select

from app.core.config import _overlay
from app.db.models import (
    AnalyticsProjectionState,
    File,
    JobKind,
    LibraryRevision,
    Metadata,
    PrinterProvider,
)
from app.modules.analytics import duckdb_projection
from app.modules.analytics.configuration import AnalyticsUnavailableReason
from app.modules.analytics.duckdb_metrics import DuckDBMetricReader
from app.modules.analytics.metric_catalog import CalendarGrain, MetricKind
from app.modules.analytics.metric_reads import (
    Calendar,
    Measurement,
    MetricFilters,
    MetricReport,
    Rate,
    SettledCollections,
    VisiblePrints,
)
from app.modules.analytics.metric_series import read_metric_report, read_metric_series
from app.modules.analytics.monthly_prints import monthly_printer_totals
from app.modules.analytics.outbox import pending_query
from app.modules.analytics.reads import MonthlyAnalyticsUnavailable, catalog_metric
from app.modules.library.model_views import statistics
from app.modules.library.model_views.access import accessible_live_model_ids_stmt
from app.modules.work import nudge
from tests.e2e._backup_helpers import setup_and_login
from tests.e2e._jobs import create_backup
from tests.factories import (
    build_printer_maintenance_log,
    build_printer_maintenance_window,
    build_tag,
    build_user,
)
from tests.factories.analytics import (
    STATISTICS_NOW,
    build_print_telemetry_summary,
    build_statistics_vault,
)


class Report:
    def __init__(self, path):
        self.path = path

    def rows(self, table, columns):
        predicate = "state IS NOT NULL" if table == "print_job" else "present"
        physical = table if table == "print_job" else f"analytics_{table}"
        with duckdb_projection.connect(self.path) as engine:
            return engine.execute(
                f"SELECT {columns} FROM {physical} WHERE {predicate} ORDER BY id"
            ).fetchall()

    def monthly(self):
        return duckdb_projection.projected_monthly_totals(self.path)


@pytest.fixture
def report(tmp_path, monkeypatch, e2e_db, work_engine):
    monkeypatch.setitem(_overlay, "data_root", tmp_path)
    monkeypatch.setitem(
        _overlay, "analytics_url", SecretStr("duckdb:///analytics/report.duckdb")
    )
    return Report(tmp_path / "analytics/report.duckdb")


@pytest.fixture
def make_statistics_vault(e2e_db):
    return lambda: build_statistics_vault(e2e_db)


def _project(work_engine):
    nudge(JobKind.ANALYTICS_PROJECT)
    work_engine.drain()


class TestStatisticsProjection:
    def test_reads_catalog_metrics_from_the_worker_projection(
        self, report, e2e_db, work_engine, make_statistics_vault
    ):
        make_statistics_vault()
        operator = build_user(e2e_db, superuser=True)
        _project(work_engine)

        result = catalog_metric(e2e_db, operator, MetricKind.SUCCESS_RATE)

        assert isinstance(result, MetricReport)
        assert [row.values["success_rate"] for row in result.rows] == [Rate(2, 3, 3)]

    def test_catalog_reports_pending_dimension_changes(
        self, report, e2e_db, work_engine, make_statistics_vault
    ):
        vault = make_statistics_vault()
        operator = build_user(e2e_db, superuser=True)
        _project(work_engine)
        ready = catalog_metric(e2e_db, operator, MetricKind.SUCCESS_RATE)
        assert isinstance(ready, MetricReport)
        assert not ready.projection.pending_fact_changes
        vault.visible.name = "Renamed"
        e2e_db.commit()

        pending = catalog_metric(e2e_db, operator, MetricKind.SUCCESS_RATE)

        assert isinstance(pending, MetricReport)
        assert pending.projection.pending_fact_changes
        assert pending.projection.generation == ready.projection.generation

    def test_catalog_waits_for_a_compatible_layout(
        self, report, e2e_db, work_engine, make_statistics_vault
    ):
        make_statistics_vault()
        operator = build_user(e2e_db, superuser=True)
        _project(work_engine)
        active = e2e_db.get_one(AnalyticsProjectionState, 1)
        active.layout_fingerprint = "0" * 64
        e2e_db.commit()

        result = catalog_metric(e2e_db, operator, MetricKind.SUCCESS_RATE)

        assert isinstance(result, MonthlyAnalyticsUnavailable)
        assert result.reason is AnalyticsUnavailableReason.REBUILDING
        # The report and its calendar series pass the same refusal through.
        report = read_metric_report(
            e2e_db, operator, MetricKind.SUCCESS_RATE, MetricFilters()
        )
        series = read_metric_series(
            e2e_db,
            operator,
            MetricKind.SUCCESS_RATE,
            MetricFilters(),
            Calendar(CalendarGrain.DAY, "UTC"),
        )
        assert report == result
        assert series == result

    @pytest.mark.asyncio
    async def test_serves_transactional_statistics_with_a_retired_url(
        self, api, tmp_path, monkeypatch, make_statistics_vault
    ):
        headers = await setup_and_login(api, tmp_path)
        make_statistics_vault()
        monkeypatch.setitem(
            _overlay,
            "analytics_url",
            SecretStr("clickhouse://legacy.invalid/printstash"),
        )

        response = await api.get(
            "/api/v1/models/stats/prints?period=all", headers=headers
        )

        assert response.status_code == 200, response.text
        assert response.json()["total_prints"] == 2

    @pytest.mark.asyncio
    async def test_restoring_a_backup_rebuilds_the_projection(
        self, api, report, e2e_db, work_engine, make_statistics_vault, tmp_path
    ):
        headers = await setup_and_login(api, tmp_path)
        vault = make_statistics_vault()
        # A backup archives every owned blob, so give each Artifact its bytes.
        for artifact in e2e_db.exec(
            select(File).where(col(File.is_external).is_(False))
        ):
            blob = (
                tmp_path / "files" / f"{artifact.id}.{artifact.file_type.value.lower()}"
            )
            blob.parent.mkdir(parents=True, exist_ok=True)
            blob.write_bytes(b"0" * artifact.size_bytes)
            artifact.path = str(blob)
        e2e_db.commit()
        _project(work_engine)
        backed_up = report.monthly()
        created = await create_backup(api, headers)
        vault.manual.deleted_at = STATISTICS_NOW
        e2e_db.commit()
        _project(work_engine)
        assert report.monthly() != backed_up
        backed_up_epoch = e2e_db.get_one(LibraryRevision, 1).epoch
        e2e_db.close()

        restored = await api.post(
            f"/api/v1/backups/{created['backup_id']}/restore", headers=headers
        )
        assert restored.status_code == 200, restored.text
        _project(work_engine)

        # The restored vault renews its epoch, so the projection is rebuilt
        # from the restored rows instead of keeping the newer trashed print.
        assert report.monthly() == backed_up == monthly_printer_totals(e2e_db)
        restored_epoch = e2e_db.get_one(LibraryRevision, 1).epoch
        assert restored_epoch != backed_up_epoch
        state = e2e_db.get_one(AnalyticsProjectionState, 1)
        assert state.source_epoch == restored_epoch
        assert not e2e_db.exec(pending_query()).first()

    def test_rebuilds_an_acknowledged_projection_for_a_new_destination(
        self, report, e2e_db, work_engine, make_statistics_vault, monkeypatch, tmp_path
    ):
        vault = make_statistics_vault()
        _project(work_engine)
        state = e2e_db.get_one(AnalyticsProjectionState, 1)
        retired_destination = sha256(
            b"clickhouse:False:legacy:8123/printstash"
        ).hexdigest()
        state.destination = retired_destination
        previous = state.applied_generation
        e2e_db.commit()
        monkeypatch.setitem(
            _overlay,
            "analytics_url",
            SecretStr("duckdb:///analytics/replacement.duckdb"),
        )

        _project(work_engine)

        replacement = tmp_path / "analytics/replacement.duckdb"
        assert replacement.is_file()
        assert (
            sum(
                row.completed
                for row in duckdb_projection.projected_monthly_totals(replacement)
            )
            == 2
        )
        with duckdb_projection.connect(replacement) as analytics:
            assert analytics.execute(
                "SELECT cost FROM print_job WHERE id = ?", [vault.manual.id]
            ).fetchone() == (0,)
        e2e_db.refresh(state)
        assert state.destination == sha256(f"duckdb:{replacement}".encode()).hexdigest()
        assert state.applied_generation == previous + 1

    def test_matches_the_monthly_reference(
        self, report, e2e_db, work_engine, make_statistics_vault
    ):
        vault = make_statistics_vault()
        _project(work_engine)
        for row in (
            vault.printer,
            vault.model,
            vault.artifact,
            vault.visible,
            vault.manual,
        ):
            row.deleted_at = STATISTICS_NOW
            e2e_db.commit()
            _project(work_engine)
            assert report.monthly() == monthly_printer_totals(e2e_db)
            row.deleted_at = None
            e2e_db.commit()
            _project(work_engine)
            assert report.monthly() == monthly_printer_totals(e2e_db)
        assert len(report.monthly()) == 4

    def test_reconciles_printer_dimension(
        self, report, e2e_db, work_engine, make_statistics_vault
    ):
        vault = make_statistics_vault()
        _project(work_engine)
        assert report.rows("printer", "id, name, provider") == [
            (vault.printer.id, "Workshop", PrinterProvider.MOONRAKER.value)
        ]
        vault.printer.name = "Workshop East"
        vault.printer.provider = PrinterProvider.OCTOPRINT
        e2e_db.commit()
        _project(work_engine)
        expected = [
            (vault.printer.id, "Workshop East", PrinterProvider.OCTOPRINT.value)
        ]
        assert report.rows("printer", "id, name, provider") == expected
        vault.printer.deleted_at = STATISTICS_NOW
        e2e_db.commit()
        _project(work_engine)
        assert report.rows("printer", "id") == []
        vault.printer.deleted_at = None
        e2e_db.commit()
        _project(work_engine)
        assert report.rows("printer", "id, name, provider") == expected

    def test_reconciles_collection_path(
        self, report, e2e_db, work_engine, make_statistics_vault
    ):
        vault = make_statistics_vault()
        _project(work_engine)
        assert (vault.visible.id, vault.visible.path) in report.rows(
            "collection", "id, path"
        )
        vault.visible.parent_id = vault.restricted.id
        vault.visible.path = f"{vault.restricted.path}/{vault.visible.slug}"
        e2e_db.commit()
        _project(work_engine)
        assert (vault.visible.id, vault.visible.path) in report.rows(
            "collection", "id, path"
        )
        assert report.rows("model", "id, collection_id") == [
            (vault.model.id, vault.visible.id)
        ]

    def test_preserves_frozen_costs(
        self, report, e2e_db, work_engine, make_statistics_vault
    ):
        vault = make_statistics_vault()
        _project(work_engine)
        vault.profile.cost_per_kg = 100
        e2e_db.commit()
        _project(work_engine)
        assert report.rows("filament_profile", "cost_per_kg, spoolman_filament_id") == [
            (100, 17)
        ]
        assert report.rows(
            "print_job",
            "cost, filament_g, production_total_cost, production_cost_estimated",
        ) == [
            (0, 0, 0, False),
            (None, None, None, None),
            (None, None, None, None),
            (None, None, None, None),
        ]

    def test_reuses_current_collection_permissions(
        self, report, e2e_db, work_engine, make_statistics_vault
    ):
        vault = make_statistics_vault()
        _project(work_engine)

        def allowed_jobs():
            visible = set(
                e2e_db.exec(accessible_live_model_ids_stmt(e2e_db, vault.viewer))
            )
            return [
                job_id
                for job_id, model_id in report.rows("print_job", "id, model_id")
                if model_id in visible
            ]

        assert allowed_jobs() == [vault.manual.id, vault.cancelled.id, vault.failed.id]
        vault.model.collection_id = vault.restricted.id
        e2e_db.commit()
        assert allowed_jobs() == []
        _project(work_engine)
        assert report.rows("model", "id, collection_id") == [
            (vault.model.id, vault.restricted.id)
        ]
        vault.model.collection_id = vault.visible.id
        e2e_db.commit()
        assert allowed_jobs() == [vault.manual.id, vault.cancelled.id, vault.failed.id]
        e2e_db.delete(vault.grant)
        e2e_db.commit()
        assert allowed_jobs() == []

    def test_supplies_the_five_period_parity_reference(
        self, report, e2e_db, work_engine, make_statistics_vault, monkeypatch
    ):
        make_statistics_vault()
        monkeypatch.setattr(statistics, "utcnow", lambda: STATISTICS_NOW)
        _project(work_engine)
        rows = report.rows(
            "print_job",
            "occurred_at, state, cost, filament_g, actual_duration_s, estimated_time_s",
        )
        for period, days in (
            ("7d", 7),
            ("30d", 30),
            ("90d", 90),
            ("1y", 365),
            ("all", None),
        ):
            legacy = statistics.print_statistics(
                e2e_db, statistics.stats_window(period)
            )
            window = [
                row
                for row in rows
                if days is None
                or row[0].replace(tzinfo=None) >= STATISTICS_NOW - timedelta(days=days)
            ]
            completed = [row for row in window if row[1] == "completed"]
            assert legacy.total_prints == len(completed)
            assert legacy.total_cost == sum(
                row[2] for row in completed if row[2] is not None
            )
            assert legacy.total_filament_g == sum(
                row[3] for row in completed if row[3] is not None
            )
            assert legacy.total_print_time_s == sum(
                row[4] if row[4] is not None else row[5]
                for row in completed
                if row[4] is not None or row[5] is not None
            )
            assert legacy.outcomes.failed == sum(row[1] == "failed" for row in window)
            assert legacy.outcomes.cancelled == sum(
                row[1] == "cancelled" for row in window
            )

    @pytest.mark.parametrize(
        ("period", "days"),
        (("7d", 7), ("30d", 30), ("90d", 90), ("1y", 365), ("all", None)),
    )
    def test_catalog_matches_transactional_headline(
        self,
        report,
        e2e_db,
        work_engine,
        make_statistics_vault,
        monkeypatch,
        period,
        days,
    ):
        make_statistics_vault()
        operator = build_user(e2e_db, superuser=True)
        now = STATISTICS_NOW.replace(tzinfo=UTC)
        monkeypatch.setattr(statistics, "utcnow", lambda: now)
        _project(work_engine)
        filters = MetricFilters(
            start_at=now - timedelta(days=days) if days is not None else None
        )
        expected = statistics.print_statistics(e2e_db, statistics.stats_window(period))

        outcomes = catalog_metric(e2e_db, operator, MetricKind.PRINT_OUTCOMES, filters)
        assert isinstance(outcomes, MetricReport)
        assert {
            name: sum(row.values[name].value for row in outcomes.rows)
            for name in ("completed", "failed", "cancelled")
        } == {
            "completed": expected.total_prints,
            "failed": expected.outcomes.failed,
            "cancelled": expected.outcomes.cancelled,
        }

        for kind, field, target, factor, digits in (
            (MetricKind.PRINT_COST, "total_cost", expected.total_cost, 1, 4),
            (
                MetricKind.PRINT_FILAMENT_KG,
                "filament_kg",
                expected.total_filament_g,
                1000,
                2,
            ),
            (
                MetricKind.PRINT_HOURS,
                "print_hours",
                expected.total_print_time_s,
                3600,
                0,
            ),
        ):
            result = catalog_metric(e2e_db, operator, kind, filters)
            assert isinstance(result, MetricReport)
            [row] = result.rows
            measure = row.values[field]
            assert isinstance(measure, Measurement)
            actual = (
                round(measure.value * factor, digits)
                if measure.value is not None
                else None
            )
            assert actual == target
            if kind is MetricKind.PRINT_COST:
                assert measure.n == expected.data_coverage.known_cost

    def test_catalog_uses_current_collection_scope_while_projection_is_pending(
        self, report, e2e_db, work_engine, make_statistics_vault
    ):
        vault = make_statistics_vault()
        _project(work_engine)

        def observed_cost():
            result = catalog_metric(e2e_db, vault.viewer, MetricKind.PRINT_COST)
            assert isinstance(result, MetricReport)
            [row] = result.rows
            return row.values["total_cost"], result.projection.pending_fact_changes

        assert observed_cost() == (Measurement(0, 1), False)
        vault.model.collection_id = vault.restricted.id
        e2e_db.commit()
        assert observed_cost() == (Measurement(None, 0), True)

        vault.model.collection_id = vault.visible.id
        e2e_db.commit()
        assert observed_cost() == (Measurement(0, 1), True)

        _project(work_engine)
        e2e_db.delete(vault.grant)
        e2e_db.commit()
        assert observed_cost() == (Measurement(None, 0), False)

    def test_catalog_rereads_print_by_print_when_a_change_lands_during_the_read(
        self, report, e2e_db, work_engine, make_statistics_vault, monkeypatch
    ):
        vault = make_statistics_vault()
        _project(work_engine)
        scopes = []
        original = DuckDBMetricReader.read

        def read(reader, request, scope):
            scopes.append(type(scope))
            rows = original(reader, request, scope)
            if len(scopes) == 1:
                # Trash the Model after DuckDB answered from the settled projection.
                vault.model.deleted_at = STATISTICS_NOW
                e2e_db.commit()
            return rows

        monkeypatch.setattr(DuckDBMetricReader, "read", read)

        result = catalog_metric(e2e_db, vault.viewer, MetricKind.PRINT_COST)

        assert isinstance(result, MetricReport)
        assert scopes == [SettledCollections, VisiblePrints]
        [row] = result.rows
        assert row.values["total_cost"] == Measurement(None, 0)

    @pytest.mark.parametrize("period", ("7d", "30d", "90d", "1y", "all"))
    def test_dashboard_response_matches_the_transactional_source(
        self, report, e2e_db, work_engine, make_statistics_vault, monkeypatch, period
    ):
        vault = make_statistics_vault()
        vault.manual.cost = 2.25
        vault.manual.filament_used_g = 35
        vault.manual.filament_g_effective = 35
        vault.manual.actual_duration_s = 210
        e2e_db.commit()
        monkeypatch.setattr(statistics, "utcnow", lambda: STATISTICS_NOW)
        expected = statistics.print_statistics(e2e_db, statistics.stats_window(period))
        _project(work_engine)

        def unavailable(*_args):
            pytest.fail("A current projection should serve the dashboard")

        monkeypatch.setattr(statistics, "_transactional_print_rows", unavailable)

        assert (
            statistics.print_statistics(e2e_db, statistics.stats_window(period))
            == expected
        )

    @pytest.mark.parametrize(
        ("subject", "remaining"),
        (
            ("model", 1),
            ("artifact", 1),
            ("visible", 1),
            ("printer", 0),
        ),
    )
    def test_dashboard_applies_trash_scope_while_projection_is_pending(
        self,
        report,
        e2e_db,
        work_engine,
        make_statistics_vault,
        monkeypatch,
        subject,
        remaining,
    ):
        vault = make_statistics_vault()
        parent = getattr(vault, subject)
        monkeypatch.setattr(statistics, "utcnow", lambda: STATISTICS_NOW)
        _project(work_engine)
        baseline = statistics.print_statistics(e2e_db, statistics.stats_window("all"))
        parent.deleted_at = STATISTICS_NOW
        e2e_db.commit()

        during_replay = statistics.print_statistics(
            e2e_db, statistics.stats_window("all")
        )

        assert during_replay.total_prints == remaining
        assert during_replay.top_models == []
        assert during_replay.outcomes.failed == during_replay.outcomes.cancelled == 0
        _project(work_engine)
        assert (
            statistics.print_statistics(e2e_db, statistics.stats_window("all"))
            == during_replay
        )
        parent.deleted_at = None
        e2e_db.commit()
        assert (
            statistics.print_statistics(e2e_db, statistics.stats_window("all"))
            == baseline
        )
        _project(work_engine)
        assert (
            statistics.print_statistics(e2e_db, statistics.stats_window("all"))
            == baseline
        )

    @pytest.mark.asyncio
    async def test_dashboard_endpoint_uses_the_current_projection(
        self,
        api,
        report,
        e2e_db,
        work_engine,
        superuser_headers,
        make_statistics_vault,
        monkeypatch,
    ):
        make_statistics_vault()
        monkeypatch.setattr(statistics, "utcnow", lambda: STATISTICS_NOW)
        expected = statistics.print_statistics(
            e2e_db, statistics.stats_window("all")
        ).model_dump(mode="json")
        _project(work_engine)

        def unavailable(*_args):
            pytest.fail("The dashboard endpoint should serve the current projection")

        monkeypatch.setattr(statistics, "_transactional_print_rows", unavailable)
        response = await api.get(
            "/api/v1/models/stats/prints?period=all", headers=superuser_headers
        )

        assert response.status_code == 200, response.text
        assert response.json() == expected

    def test_dashboard_falls_back_when_the_projection_cannot_be_read(
        self, report, e2e_db, work_engine, make_statistics_vault, monkeypatch
    ):
        make_statistics_vault()
        monkeypatch.setattr(statistics, "utcnow", lambda: STATISTICS_NOW)
        expected = statistics.print_statistics(e2e_db, statistics.stats_window("all"))
        _project(work_engine)
        with duckdb_projection.connect(report.path) as engine:
            engine.execute("DROP TABLE analytics_model")

        assert (
            statistics.print_statistics(e2e_db, statistics.stats_window("all"))
            == expected
        )

    def test_dashboard_falls_back_when_replay_finishes_during_the_read(
        self, report, e2e_db, work_engine, make_statistics_vault, monkeypatch
    ):
        vault = make_statistics_vault()
        _project(work_engine)
        read = duckdb_projection.dashboard_print_rows

        def read_during_replay(path, start_at, end_at):
            rows = read(path, start_at, end_at)
            vault.manual.deleted_at = STATISTICS_NOW
            e2e_db.commit()
            _project(work_engine)
            return rows

        monkeypatch.setattr(
            duckdb_projection, "dashboard_print_rows", read_during_replay
        )
        result = statistics.print_statistics(e2e_db, statistics.stats_window("all"))

        assert result.total_prints == 1
        assert result.total_cost is None

    def test_tombstones_dependent_library_rows(
        self, report, e2e_db, work_engine, make_statistics_vault
    ):
        vault = make_statistics_vault()
        tag = build_tag(e2e_db)
        vault.model.tags.append(tag)
        e2e_db.commit()
        _project(work_engine)
        assert report.rows("model", "tag_ids") == [(str(tag.id),)]
        assert report.rows("revision", "id, model_id, is_recommended") == [
            (vault.artifact.id, vault.model.id, True)
        ]
        assert report.rows("artifact", "id, size_bytes") == [
            (vault.artifact.id, vault.artifact.size_bytes)
        ]
        vault.artifact.revision_label = "Revised"
        vault.artifact.size_bytes += 1
        tag.deleted_at = STATISTICS_NOW
        e2e_db.commit()
        _project(work_engine)
        assert report.rows("revision", "revision_label") == [("Revised",)]
        assert report.rows("artifact", "size_bytes") == [(vault.artifact.size_bytes,)]
        assert report.rows("model", "tag_ids") == [(None,)]

        vault.visible.deleted_at = STATISTICS_NOW
        e2e_db.commit()
        _project(work_engine)
        for table in ("collection", "model", "revision", "artifact"):
            assert (
                vault.visible.id
                if table == "collection"
                else vault.model.id
                if table == "model"
                else vault.artifact.id,
            ) not in report.rows(table, "id")
        vault.visible.deleted_at = None
        e2e_db.commit()
        _project(work_engine)
        assert report.rows("artifact", "id") == [(vault.artifact.id,)]

    @pytest.mark.parametrize(
        ("table", "builder", "target", "field", "original", "correction"),
        [
            (
                "maintenance_event",
                build_printer_maintenance_log,
                "printer",
                "counter_value",
                None,
                15,
            ),
            (
                "maintenance_window",
                build_printer_maintenance_window,
                "printer",
                "reason",
                None,
                None,
            ),
            (
                "print_telemetry_summary",
                build_print_telemetry_summary,
                "manual",
                "missed_samples",
                1,
                2,
            ),
        ],
    )
    def test_reconciles_printer_dependent_facts(
        self,
        report,
        e2e_db,
        work_engine,
        make_statistics_vault,
        table,
        builder,
        target,
        field,
        original,
        correction,
    ):
        vault = make_statistics_vault()
        _project(work_engine)
        row = builder(e2e_db, getattr(vault, target))
        if table == "maintenance_window":
            field = "ends_at"
            original = row.ends_at
            correction = original + timedelta(hours=1)

        def values():
            return [
                value.replace(tzinfo=None) if isinstance(value, datetime) else value
                for (value,) in report.rows(table, field)
            ]

        _project(work_engine)
        assert values() == [original]
        setattr(row, field, correction)
        e2e_db.commit()
        _project(work_engine)
        assert values() == [correction]
        vault.printer.deleted_at = STATISTICS_NOW
        e2e_db.commit()
        _project(work_engine)
        assert values() == []
        vault.printer.deleted_at = None
        e2e_db.commit()
        _project(work_engine)
        assert values() == [correction]

    def test_reconciles_observed_spool(
        self, report, e2e_db, work_engine, make_statistics_vault
    ):
        vault = make_statistics_vault()
        _project(work_engine)
        assert report.rows("spool", "id, spool_name") == [(7, "Sample roll")]
        vault.manual.spool_id = 8
        vault.manual.spool_name = "Replacement roll"
        e2e_db.commit()
        _project(work_engine)
        assert report.rows("spool", "id, spool_name") == [(8, "Replacement roll")]
        vault.manual.deleted_at = STATISTICS_NOW
        e2e_db.commit()
        _project(work_engine)
        assert report.rows("spool", "id") == []
        vault.manual.deleted_at = None
        e2e_db.commit()
        _project(work_engine)
        assert report.rows("spool", "id") == [(8,)]

    def test_reconciles_user_dimension(
        self, report, e2e_db, work_engine, make_statistics_vault
    ):
        vault = make_statistics_vault()
        _project(work_engine)
        assert (vault.viewer.id, vault.viewer.username) in report.rows(
            "user", "id, username"
        )
        vault.viewer.username = "renamed"
        e2e_db.commit()
        _project(work_engine)
        assert (vault.viewer.id, "renamed") in report.rows("user", "id, username")
        vault.viewer.deleted_at = STATISTICS_NOW
        e2e_db.commit()
        _project(work_engine)
        assert (vault.viewer.id,) not in report.rows("user", "id")
        vault.viewer.deleted_at = None
        e2e_db.commit()
        _project(work_engine)
        assert (vault.viewer.id,) in report.rows("user", "id")

    def test_projects_slicer_corrections(
        self, report, e2e_db, work_engine, make_statistics_vault
    ):
        vault = make_statistics_vault()
        _project(work_engine)
        assert report.rows("print_job", "source, gcode_revision_id, wall_loops")[
            :2
        ] == [("vault", vault.artifact.id, 2), ("external", None, None)]
        metadata = e2e_db.exec(
            select(Metadata).where(Metadata.file_id == vault.artifact.id)
        ).one()
        metadata.wall_loops = 5
        e2e_db.commit()
        _project(work_engine)
        assert report.rows("print_job", "wall_loops") == [(5,), (None,), (5,), (5,)]
