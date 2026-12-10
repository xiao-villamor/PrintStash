"""Printer history reconstructs only the time covered by the telemetry ledger."""

from datetime import UTC, datetime, timedelta

import pytest

from app.core.telemetry_sampling import TelemetryInterval
from app.modules.analytics.duckdb_projection import connect, rebuild_print_projection
from app.modules.analytics.duckdb_state_intervals import (
    PrinterStateInterval,
    StateIntervalRange,
    read_printer_state_intervals,
)
from app.modules.analytics.duckdb_state_rollups import STATE_ROLLUP_TABLE
from app.modules.analytics.telemetry import (
    TelemetryPrinterState as State,
)
from app.modules.analytics.telemetry import (
    TelemetrySample,
    append_duckdb,
)

_MIDNIGHT = datetime(2026, 3, 1, tzinfo=UTC)


def _at(seconds: float) -> datetime:
    return _MIDNIGHT + timedelta(seconds=seconds)


class TestReadPrinterStateIntervals:
    def test_derives_maximal_intervals_across_the_month_boundary(self, tmp_path):
        path = tmp_path / "ledger.duckdb"
        # Input order and repeated occurrences are independent of read order.
        append_duckdb(
            path,
            [
                TelemetrySample(
                    10, _at(i), state, None, None, None, None, None, None, None
                )
                for i, state in (
                    (0, State.PRINTING),
                    (-5, State.PRINTING),
                    (5, State.PAUSED),
                    (5, State.PAUSED),
                    (10, State.IDLE),
                    (20, State.OFFLINE),
                    (25, State.PRINTING),
                )
            ],
            None,
            interval=TelemetryInterval.SECONDS_5,
        )
        with connect(path) as engine:
            result = read_printer_state_intervals(
                engine, 10, StateIntervalRange(_at(-7), _at(25))
            )
        assert result == [
            PrinterStateInterval(10, _at(-7), _at(-5), None),
            PrinterStateInterval(10, _at(-5), _at(5), State.PRINTING),
            PrinterStateInterval(10, _at(5), _at(10), State.PAUSED),
            PrinterStateInterval(10, _at(10), _at(15), State.IDLE),
            PrinterStateInterval(10, _at(15), _at(20), None),
            PrinterStateInterval(10, _at(20), _at(25), State.OFFLINE),
        ]

    def test_clips_boundary_samples_to_half_open_bounds(self, tmp_path):
        path = tmp_path / "ledger.duckdb"
        append_duckdb(
            path,
            [
                TelemetrySample(
                    10, _at(i), state, None, None, None, None, None, None, None
                )
                for i, state in (
                    (-4, State.PAUSED),
                    (-2, State.IDLE),
                    (0.25, State.PRINTING),
                    (2, State.IDLE),
                )
            ],
            None,
            interval=TelemetryInterval.SECONDS_5,
        )
        with connect(path) as engine:
            result = read_printer_state_intervals(
                engine, 10, StateIntervalRange(_at(0), _at(2))
            )
        assert result == [
            PrinterStateInterval(10, _at(0), _at(0.25), State.IDLE),
            PrinterStateInterval(10, _at(0.25), _at(2), State.PRINTING),
        ]

    def test_marks_the_tail_after_the_last_sample_as_unknown(self, tmp_path):
        path = tmp_path / "ledger.duckdb"
        append_duckdb(
            path,
            [
                TelemetrySample(
                    10, _at(0), State.PRINTING, None, None, None, None, None, None, None
                )
            ],
            None,
            interval=TelemetryInterval.SECONDS_5,
        )
        with connect(path) as engine:
            result = read_printer_state_intervals(
                engine, 10, StateIntervalRange(_at(0), _at(12))
            )
        assert result == [
            PrinterStateInterval(10, _at(0), _at(5), State.PRINTING),
            PrinterStateInterval(10, _at(5), _at(12), None),
        ]

    def test_refreshes_the_next_hour_after_a_late_sample(self, tmp_path):
        path = tmp_path / "ledger.duckdb"
        append_duckdb(
            path,
            [
                TelemetrySample(
                    10, _at(3596), State.IDLE, None, None, None, None, None, None, None
                )
            ],
            None,
            interval=TelemetryInterval.SECONDS_5,
        )
        append_duckdb(
            path,
            [
                TelemetrySample(
                    10,
                    _at(3598),
                    State.PAUSED,
                    None,
                    None,
                    None,
                    None,
                    None,
                    None,
                    None,
                )
            ],
            None,
            interval=TelemetryInterval.SECONDS_5,
        )
        with connect(path) as engine:
            result = read_printer_state_intervals(
                engine, 10, StateIntervalRange(_at(3597), _at(3605))
            )
        assert result == [
            PrinterStateInterval(10, _at(3597), _at(3598), State.IDLE),
            PrinterStateInterval(10, _at(3598), _at(3603), State.PAUSED),
            PrinterStateInterval(10, _at(3603), _at(3605), None),
        ]

    def test_pruning_removes_state_carried_into_the_next_hour(self, tmp_path):
        path = tmp_path / "ledger.duckdb"
        append_duckdb(
            path,
            [
                TelemetrySample(
                    10, _at(3598), State.IDLE, None, None, None, None, None, None, None
                )
            ],
            None,
            interval=TelemetryInterval.SECONDS_5,
        )
        append_duckdb(
            path, [], 1, at=_at(86400 + 3599), interval=TelemetryInterval.SECONDS_5
        )
        with connect(path) as engine:
            result = read_printer_state_intervals(
                engine, 10, StateIntervalRange(_at(3599), _at(3605))
            )
        assert result == [PrinterStateInterval(10, _at(3599), _at(3605), None)]

    def test_keeps_a_gap_between_observations_of_the_same_state(self, tmp_path):
        path = tmp_path / "ledger.duckdb"
        append_duckdb(
            path,
            [
                TelemetrySample(
                    10, _at(i), State.PRINTING, None, None, None, None, None, None, None
                )
                for i in (0, 10)
            ],
            None,
            interval=TelemetryInterval.SECONDS_5,
        )

        with connect(path) as engine:
            result = read_printer_state_intervals(
                engine, 10, StateIntervalRange(_at(0), _at(15))
            )
        assert result == [
            PrinterStateInterval(10, _at(0), _at(5), State.PRINTING),
            PrinterStateInterval(10, _at(5), _at(10), None),
            PrinterStateInterval(10, _at(10), _at(15), State.PRINTING),
        ]

    def test_backfills_state_carried_into_an_empty_month(self, tmp_path):
        path = tmp_path / "ledger.duckdb"
        append_duckdb(
            path,
            [
                TelemetrySample(
                    10,
                    _at(-2),
                    State.PRINTING,
                    None,
                    None,
                    None,
                    None,
                    None,
                    None,
                    None,
                )
            ],
            None,
            interval=TelemetryInterval.SECONDS_5,
        )
        period = StateIntervalRange(_at(0), _at(5))
        with connect(path) as engine:
            engine.execute(f"DROP TABLE {STATE_ROLLUP_TABLE}")
            before_upgrade = read_printer_state_intervals(engine, 10, period)

        append_duckdb(path, [], None, interval=TelemetryInterval.SECONDS_5)

        with connect(path) as engine:
            after_upgrade = read_printer_state_intervals(engine, 10, period)
        assert (
            before_upgrade
            == after_upgrade
            == [
                PrinterStateInterval(10, _at(0), _at(3), State.PRINTING),
                PrinterStateInterval(10, _at(3), _at(5), None),
            ]
        )

    def test_marks_pruned_history_as_unknown(self, tmp_path):
        path = tmp_path / "ledger.duckdb"
        append_duckdb(
            path,
            [
                TelemetrySample(
                    10, _at(i), state, None, None, None, None, None, None, None
                )
                for i, state in ((0, State.PRINTING), (5, State.IDLE))
            ],
            1,
            at=_at(86405),
            interval=TelemetryInterval.SECONDS_5,
        )
        with connect(path) as engine:
            result = read_printer_state_intervals(
                engine, 10, StateIntervalRange(_at(0), _at(10))
            )
        assert result == [
            PrinterStateInterval(10, _at(0), _at(5), None),
            PrinterStateInterval(10, _at(5), _at(10), State.IDLE),
        ]

    @pytest.mark.parametrize("with_ledger", [False, True])
    def test_reports_a_gap_for_a_printer_without_observations(
        self, db_session, tmp_path, with_ledger
    ):
        path = tmp_path / "ledger.duckdb"
        rebuild_print_projection(db_session, path)
        if with_ledger:
            append_duckdb(
                path,
                [
                    TelemetrySample(
                        11,
                        _at(0),
                        State.PRINTING,
                        None,
                        None,
                        None,
                        None,
                        None,
                        None,
                        None,
                    )
                ],
                None,
                interval=TelemetryInterval.SECONDS_5,
            )
        with connect(path) as engine:
            result = read_printer_state_intervals(
                engine, 10, StateIntervalRange(_at(0), _at(12))
            )
        assert result == [PrinterStateInterval(10, _at(0), _at(12), None)]


def _printing(*seconds: float) -> list[TelemetrySample]:
    return [
        TelemetrySample(10, _at(at), State.PRINTING, None, *(None,) * 6)
        for at in seconds
    ]


def _without_rollups(path) -> None:
    with connect(path) as engine:
        engine.execute(f"DROP TABLE {STATE_ROLLUP_TABLE}")


class TestSamplingIntervals:
    """Each sample covers the interval it was taken at, whatever it is now.

    Old rows were written every 5 seconds and carry no interval. A 30-second
    sample must not read as 5 seconds of state and 25 seconds of gap.
    """

    @pytest.mark.parametrize("rolled", [True, False], ids=["rollups", "raw"])
    def test_a_sample_covers_the_interval_it_was_taken_at(self, tmp_path, rolled):
        path = tmp_path / "ledger.duckdb"
        append_duckdb(
            path, _printing(0, 30), None, interval=TelemetryInterval.SECONDS_30
        )
        if not rolled:
            _without_rollups(path)
        with connect(path) as engine:
            result = read_printer_state_intervals(
                engine, 10, StateIntervalRange(_at(0), _at(70))
            )
        assert result == [
            PrinterStateInterval(10, _at(0), _at(60), State.PRINTING),
            PrinterStateInterval(10, _at(60), _at(70), None),
        ]

    @pytest.mark.parametrize("rolled", [True, False], ids=["rollups", "raw"])
    def test_samples_across_an_interval_change_join_up(self, tmp_path, rolled):
        path = tmp_path / "ledger.duckdb"
        append_duckdb(path, _printing(0, 5), None, interval=TelemetryInterval.SECONDS_5)
        append_duckdb(
            path, _printing(10, 40), None, interval=TelemetryInterval.SECONDS_30
        )
        if not rolled:
            _without_rollups(path)
        with connect(path) as engine:
            result = read_printer_state_intervals(
                engine, 10, StateIntervalRange(_at(0), _at(80))
            )
        assert result == [
            PrinterStateInterval(10, _at(0), _at(70), State.PRINTING),
            PrinterStateInterval(10, _at(70), _at(80), None),
        ]

    def test_a_ledger_from_before_the_interval_was_recorded_reads_as_five_seconds(
        self, tmp_path
    ):
        from app.modules.analytics import duckdb_telemetry

        path = tmp_path / "ledger.duckdb"
        append_duckdb(path, _printing(0), None, interval=TelemetryInterval.SECONDS_30)
        with connect(path) as engine:
            partitions = duckdb_telemetry._partitions(engine)
            engine.execute("DROP VIEW printer_telemetry")
            for table in partitions | {"printer_telemetry_schema"}:
                engine.execute(f"ALTER TABLE {table} DROP COLUMN cadence_seconds")
            (partition,) = partitions
            engine.execute(
                f"CREATE VIEW printer_telemetry AS SELECT * FROM {partition}"
            )
            engine.execute(f"DROP TABLE {STATE_ROLLUP_TABLE}")

            before = read_printer_state_intervals(
                engine, 10, StateIntervalRange(_at(0), _at(10))
            )
        append_duckdb(path, _printing(40), None, interval=TelemetryInterval.SECONDS_30)
        with connect(path) as engine:
            stored = engine.execute(
                "SELECT sampled_at, cadence_seconds FROM printer_telemetry "
                "ORDER BY sampled_at"
            ).fetchall()

        assert before == [
            PrinterStateInterval(10, _at(0), _at(5), State.PRINTING),
            PrinterStateInterval(10, _at(5), _at(10), None),
        ]
        assert [seconds for _, seconds in stored] == [None, 30]
