"""Portable telemetry is validated before restore replaces the active ledger."""

import json
from datetime import UTC, datetime

import pytest
from pydantic import SecretStr

from app.core.config import _overlay
from app.modules.analytics.duckdb_projection import connect
from app.modules.analytics.telemetry import append_duckdb, from_snapshot
from app.modules.analytics.telemetry_archive import (
    export_ledger,
    restore_ledger,
    validate_ledger,
)


@pytest.fixture
def archive_database(monkeypatch, tmp_path):
    monkeypatch.setitem(_overlay, "data_root", tmp_path)
    monkeypatch.setitem(
        _overlay, "analytics_url", SecretStr("duckdb:///analytics.duckdb")
    )
    return tmp_path / "analytics.duckdb"


class TestTelemetryArchive:
    def test_omits_a_projection_without_a_ledger(self, archive_database, tmp_path):
        with connect(archive_database):
            pass
        archive = tmp_path / "ledger.jsonl"

        assert export_ledger(archive) is None
        assert not archive.exists()

    def test_does_not_create_a_database_when_restoring_an_absent_ledger(
        self, archive_database, tmp_path
    ):
        restore_ledger(tmp_path / "missing.jsonl")

        assert not archive_database.exists()

    def test_requires_a_destination_for_an_archived_ledger(self, tmp_path, monkeypatch):
        monkeypatch.setitem(_overlay, "analytics_url", SecretStr(""))
        archive = tmp_path / "ledger.jsonl"
        archive.touch()

        with pytest.raises(RuntimeError, match="backup_telemetry_destination_required"):
            restore_ledger(archive)

    @pytest.mark.parametrize(
        "corruption", ["duplicate", "truncated", "invalid", "count"]
    )
    def test_rejects_an_invalid_ledger(self, archive_database, tmp_path, corruption):
        append_duckdb(
            archive_database, [from_snapshot(1, datetime.now(UTC), None, None)], 90
        )
        archive = tmp_path / "ledger.jsonl"
        manifest = export_ledger(archive)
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

        with pytest.raises(RuntimeError, match="backup_telemetry_invalid"):
            validate_ledger(archive, count)
