"""Losing an installation together with the key of its secrets, on a real database."""

from __future__ import annotations

import ast
from pathlib import Path

import pytest
from cryptography.fernet import Fernet
from sqlalchemy import text
from sqlmodel import SQLModel

import app
from app.core.config import _overlay
from app.db.encrypted import EncryptedText
from app.db.models import SystemConfig
from tests.integration._backup_harness import BackupEnv

APP = Path(app.__file__).parent
OWNERS = {APP / "core/secrets.py", APP / "db/encrypted.py"}


def _calls(tree: ast.AST, name: str) -> list[ast.Call]:
    return [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and name in (getattr(node.func, "id", None), getattr(node.func, "attr", None))
    ]


def _columns_encrypted_by_hand() -> set[str]:
    """The columns that code outside the encrypted type protects by itself.

    Each is written as ``row.column = encrypt_secret(...)`` or ``column=`` of a
    constructor, or read as ``decrypt_secret(row.column)``. A module that encrypts and
    shows no column fails here, so a new one cannot stay out of the restore.
    """
    found: set[str] = set()
    for path in sorted(set(APP.rglob("*.py")) - OWNERS):
        tree = ast.parse(path.read_text())
        if not _calls(tree, "encrypt_secret"):
            continue
        names = set()
        for call in _calls(tree, "decrypt_secret"):
            (value,) = call.args
            assert isinstance(value, ast.Attribute), f"{path}:{call.lineno}"
            names.add(value.attr)
        for node in ast.walk(tree):
            match node:
                case ast.keyword(arg=str(name), value=value):
                    written = [name]
                case ast.Assign(targets=targets, value=value):
                    written = [t.attr for t in targets if isinstance(t, ast.Attribute)]
                case _:
                    continue
            if written and _calls(value, "encrypt_secret"):
                names.update(written)
        assert names, f"{path} encrypts a value and names no column"
        found |= names
    return found


def _encrypted() -> list[tuple[str, str]]:
    by_hand = _columns_encrypted_by_hand()
    columns = [
        (table.name, column.name)
        for table in SQLModel.metadata.tables.values()
        for column in table.columns
        if isinstance(column.type, EncryptedText) or column.name in by_hand
    ]
    unknown = by_hand - {column for _, column in columns}
    assert not unknown, f"not columns of a table: {unknown}"
    return sorted(columns)


ENCRYPTED = _encrypted()
CONFIGURED = [
    column.name
    for column in SystemConfig.__table__.columns
    if column.name.startswith(("oidc_", "s3_", "backup_s3_", "storage_provider"))
    or column.name in {"jwt_secret", "spoolman_api_key", "makerworld_token"}
] + ["storage_backend"]


def lose_the_installation(
    env: BackupEnv, monkeypatch: pytest.MonkeyPatch, *, key_kept: bool = False
) -> None:
    """Continue as a new installation: nothing configured, and usually another key."""
    with env.new_session() as session:
        connection = session.connection()
        connection.execute(text("PRAGMA defer_foreign_keys = ON"))
        connection.execute(text("DELETE FROM external_libraries"))
        for table in {table for table, _ in ENCRYPTED} - {"system_config"}:
            connection.execute(text(f"DELETE FROM {table}"))
        forgotten = ", ".join(f"{column} = NULL" for column in CONFIGURED)
        connection.execute(text(f"UPDATE system_config SET {forgotten}"))
        session.commit()
    if key_kept:
        return
    monkeypatch.setitem(_overlay, "secrets_key", Fernet.generate_key().decode())
