"""Restoring a vault suspends collection until its outlets are verified."""

import sqlite3
from pathlib import Path

from app.modules.backups.backup import restore_meters


class TestRestoreMeters:
    def test_stops_sampling_before_restored_database_goes_live(
        self, tmp_path: Path
    ) -> None:
        path = tmp_path / "staged.sqlite"
        with sqlite3.connect(path) as db:
            db.executescript("""
            CREATE TABLE energy_connections (health TEXT, version INTEGER, error_code TEXT);
            INSERT INTO energy_connections VALUES ('connected',3,NULL),('retired',4,NULL);
            CREATE TABLE energy_work (due_at TEXT, lease_id TEXT, health TEXT);
            INSERT INTO energy_work VALUES ('2024-01-02','busy','checking');
            CREATE TABLE energy_bindings (started_at TEXT,ended_at TEXT,health TEXT);
            INSERT INTO energy_bindings VALUES ('2024-01-01',NULL,'connected');
            CREATE TABLE energy_readings (value INTEGER);
            INSERT INTO energy_readings VALUES (42);
            """)
            for _ in range(2):
                restore_meters.pause_restored_meters(path)
            assert db.execute(
                "SELECT health,version FROM energy_connections ORDER BY health"
            ).fetchall() == [("paused", 4), ("retired", 4)]
            assert db.execute(
                "SELECT due_at, lease_id FROM energy_work"
            ).fetchone() == (
                None,
                None,
            )
            assert (
                db.execute("SELECT ended_at FROM energy_bindings").fetchone()[0]
                is not None
            )
            assert db.execute("SELECT value FROM energy_readings").fetchone() == (42,)

    def test_restores_legacy_database_without_meters(self, tmp_path: Path) -> None:
        path = tmp_path / "legacy.sqlite"
        with sqlite3.connect(path) as db:
            db.execute("CREATE TABLE legacy (id INTEGER)")
            restore_meters.pause_restored_meters(path)
            assert db.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall() == [("legacy",)]
