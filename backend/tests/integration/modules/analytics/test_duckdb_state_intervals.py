"""Printer history reconstructs only the time covered by the telemetry ledger."""

from datetime import UTC, datetime, timedelta

import pytest

from app.modules.analytics.duckdb_projection import connect, rebuild_print_projection
from app.modules.analytics.duckdb_state_intervals import (
    PrinterStateInterval,
    StateIntervalRange,
    read_printer_state_intervals,
)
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
        )
        with connect(path) as engine:
            result = read_printer_state_intervals(
                engine, 10, StateIntervalRange(_at(0), _at(12))
            )
        assert result == [
            PrinterStateInterval(10, _at(0), _at(5), State.PRINTING),
            PrinterStateInterval(10, _at(5), _at(12), None),
        ]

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
            )
        with connect(path) as engine:
            result = read_printer_state_intervals(
                engine, 10, StateIntervalRange(_at(0), _at(12))
            )
        assert result == [PrinterStateInterval(10, _at(0), _at(12), None)]
