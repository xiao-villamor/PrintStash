"""Disable external polling in the staged SQLite snapshot before either engine imports it."""

import sqlite3
from contextlib import closing
from pathlib import Path

from app.core.time import utcnow


def pause_restored_meters(database_path: Path) -> None:
    # Do this before the swap, without decrypting credentials. A restored LAN
    # address may identify an entirely different device at the new location.
    with closing(sqlite3.connect(database_path)) as connection, connection:
        if not connection.execute("PRAGMA table_info(energy_connections)").fetchone():
            return
        clock = utcnow().replace(tzinfo=None).isoformat(sep=" ")
        connection.execute(
            "UPDATE energy_connections SET health='paused', version=version+1, "
            "error_code='restore_requires_probe' WHERE health NOT IN ('paused','retired')"
        )
        connection.execute(
            "UPDATE energy_bindings SET health='paused', ended_at=max(started_at, ?) "
            "WHERE ended_at IS NULL",
            (clock,),
        )
        connection.execute(
            "UPDATE energy_work SET due_at=NULL, lease_id=NULL, health='paused'"
        )
