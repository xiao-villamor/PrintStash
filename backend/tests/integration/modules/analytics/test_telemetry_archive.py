"""Portable telemetry is validated before restore replaces the active ledger."""

import json
from datetime import UTC, datetime

import pytest
from pydantic import SecretStr

from app.core.config import _overlay
from app.core.telemetry_sampling import TelemetryInterval
from app.modules.analytics.duckdb_projection import connect
from app.modules.analytics.telemetry import append_duckdb, from_snapshot
from app.modules.analytics.telemetry_archive import (
    export_ledger,
    restore_ledger,
    validate_ledger,
)
from app.modules.analytics.telemetry_series import (
    TemperatureSeries,
    read_temperature_series,
)


@pytest.fixture
def archive_database(monkeypatch, tmp_path):
    monkeypatch.setitem(_overlay, "data_root", tmp_path)
    monkeypatch.setitem(
        _overlay, "analytics_url", SecretStr("duckdb:///analytics.duckdb")
    )
    return tmp_path / "analytics.duckdb"


class TestTelemetryArchive:
    def test_restores_historical_readings_from_the_portable_archive(
        self, archive_database, tmp_path
    ):
        # The previous server exported UTC DateTime64 and Enum8 values as JSON
        # timestamps and state strings in the same backup member.
        archive = tmp_path / "printer-telemetry.jsonl"
        archive.write_text(
            '{"printer_id":1,"sampled_at":"2026-01-02T03:04:05.123456+00:00",'
            '"state":"printing","print_job_id":73,"nozzle_c":210.5,"bed_c":60.0,'
            '"chamber_c":null,"progress":25.0,"fan":0.0,"speed":100.0}\n'
        )
        with archive.open("rb") as rows:
            validate_ledger(rows, 1)

        restore_ledger(archive)

        with connect(archive_database) as analytics:
            assert analytics.sql("SELECT * FROM printer_telemetry").fetchall() == [
                (
                    1,
                    datetime(2026, 1, 2, 3, 4, 5, 123456),
                    "printing",
                    73,
                    210.5,
                    60.0,
                    None,
                    25.0,
                    0.0,
                    100.0,
                    None,
                    None,
                    # A backup from before the interval was recorded: 5 s.
                    None,
                )
            ]
        series = read_temperature_series(
            1,
            datetime(2026, 1, 2, tzinfo=UTC),
            datetime(2026, 1, 3, tzinfo=UTC),
            interval=TelemetryInterval.SECONDS_5,
        )
        assert isinstance(series, TemperatureSeries)
        [sample] = [point for point in series.points if point.samples]
        assert (sample.samples, sample.nozzle_min_c, sample.nozzle_max_c) == (
            1,
            210.5,
            210.5,
        )

    def test_omits_a_projection_without_a_ledger(self, archive_database, tmp_path):
        with connect(archive_database):
            pass
        archive = tmp_path / "ledger.jsonl"

        assert export_ledger(archive) is None
        assert not archive.exists()

    def test_does_not_create_a_database_when_restoring_an_absent_ledger(
        self, archive_database
    ):
        restore_ledger(None)

        assert not archive_database.exists()

    @pytest.mark.parametrize("url", ["", "clickhouse://legacy.invalid/printstash"])
    def test_requires_a_destination_for_an_archived_ledger(
        self, tmp_path, monkeypatch, url
    ):
        monkeypatch.setitem(_overlay, "analytics_url", SecretStr(url))
        archive = tmp_path / "ledger.jsonl"
        archive.touch()

        with pytest.raises(RuntimeError, match="backup_telemetry_destination_required"):
            restore_ledger(archive)

    @pytest.mark.parametrize(
        "corruption", ["duplicate", "truncated", "invalid", "count"]
    )
    def test_rejects_an_invalid_ledger(self, archive_database, tmp_path, corruption):
        append_duckdb(
            archive_database,
            [from_snapshot(1, datetime.now(UTC), None, None)],
            90,
            interval=TelemetryInterval.SECONDS_5,
        )
        archive = tmp_path / "ledger.jsonl"
        manifest = export_ledger(archive)
        assert manifest is not None
        assert manifest["rows"] == 1
        row = archive.read_text()
        count = 1
        match corruption:
            case "duplicate":
                archive.write_text(row + row)
            case "truncated":
                archive.write_text(row.rstrip("\n"))
            case "invalid":
                entry = json.loads(row)
                entry["state"] = "broken"
                archive.write_text(json.dumps(entry) + "\n")
            case "count":
                count = 2

        with (
            archive.open("rb") as rows,
            pytest.raises(RuntimeError, match="backup_telemetry_invalid"),
        ):
            validate_ledger(rows, count)

    @pytest.mark.parametrize("with_ledger", [True, False])
    def test_replacement_resets_legacy_retention(
        self, archive_database, tmp_path, with_ledger
    ):
        archive = tmp_path / "ledger.jsonl"
        point = datetime(2026, 1, 1, tzinfo=UTC)
        if with_ledger:
            append_duckdb(
                archive_database,
                [from_snapshot(1, point, None, None)],
                90,
                interval=TelemetryInterval.SECONDS_5,
            )
            export_ledger(archive)
        append_duckdb(
            archive_database,
            [from_snapshot(2, point.replace(year=2027), None, None)],
            90,
            interval=TelemetryInterval.SECONDS_5,
        )
        with connect(archive_database) as engine:
            engine.execute("ALTER TABLE printer_telemetry_retention DROP COLUMN days")

        restore_ledger(archive if with_ledger else None)

        with connect(archive_database) as engine:
            assert (
                engine.execute(
                    "SELECT pruned_at, days FROM printer_telemetry_retention"
                ).fetchall()
                == []
            )
            assert engine.execute(
                "SELECT printer_id FROM printer_telemetry"
            ).fetchall() == ([(1,)] if with_ledger else [])

    def test_missing_archive_rolls_back_replacement(self, archive_database, tmp_path):
        point = datetime(2026, 1, 1, tzinfo=UTC)
        append_duckdb(
            archive_database,
            [from_snapshot(2, point, None, None)],
            90,
            interval=TelemetryInterval.SECONDS_5,
        )

        with pytest.raises(FileNotFoundError):
            restore_ledger(tmp_path / "lost.jsonl")

        with connect(archive_database) as engine:
            assert engine.execute(
                "SELECT printer_id FROM printer_telemetry"
            ).fetchall() == [(2,)]
            assert engine.execute(
                "SELECT pruned_at, days FROM printer_telemetry_retention"
            ).fetchall() == [(point.replace(tzinfo=None), 90)]
