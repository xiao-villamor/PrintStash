"""One new vault, built once per process and copied for each test that needs a file.

The file is what a new installation has: the current schema, and the revision it is
at. A schema built without its revision is a vault no release produces, and the
migration runner has to compare all of it with the models before it dares adopt it.
The file is already in write-ahead mode, so the first connections of a test may race.
"""

from __future__ import annotations

import sqlite3
import tempfile
from functools import cache
from pathlib import Path

from app.db.migrate import run_migrations


@cache
def _new_vault() -> bytes:
    with tempfile.TemporaryDirectory(prefix="printstash-new-vault-") as directory:
        path = Path(directory) / "vault.sqlite"
        run_migrations(f"sqlite:///{path}")
        connection = sqlite3.connect(path)
        connection.execute("PRAGMA journal_mode=WAL")
        connection.close()
        return path.read_bytes()


def create_vault_database(path: Path) -> None:
    """Write a new vault to *path*, which must not exist yet."""
    with path.open("xb") as file:
        file.write(_new_vault())
