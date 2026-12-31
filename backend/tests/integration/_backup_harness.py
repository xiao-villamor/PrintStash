"""A self-contained, file-based vault for the backup tests.

The suite's shared in-memory engine cannot be used here: `create_backup` reads the
SQLite database *as a file* and `restore_backup` writes the file back, so a backup test
needs a real on-disk database and a real storage root. This module owns that harness so
the service tests and the router tests share one definition instead of two that drift.

Fixtures live in ``tests/integration/conftest.py``; the builders below are what they
call.
"""

from __future__ import annotations

import hashlib
import io
import json
import tarfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Iterator

import pytest
from sqlalchemy import event
from sqlmodel import Session, create_engine, select

import app.modules.backups.backup.restore as backup_restore
import app.modules.backups.backup.targets as backup_targets
import app.modules.storage.storage_backend.local as storage_local
import app.modules.storage.storage_backend.runtime as storage_runtime
import app.runtime.maintenance as backup_maintenance
from alembic import command
from app.core.config import _overlay
from app.db.migrate import _alembic_config
from app.db.models import Document, DocumentKind, File, FileType, Model, User
from app.db.session import (
    SQLiteSessionFactory,
    _set_sqlite_pragmas,
    override_session_factory,
)
from app.modules.backups.backup.contracts import BackupMeta
from app.modules.identity.auth import create_access_token, hash_password
from app.modules.storage.storage_backend.runtime import get_backend
from app.modules.storage.storage_ownership import replace_owned_bytes
from tests._vault_database import create_vault_database
from tests.factories import store_owned_bytes as _store_owned_bytes
from tests.factories.library import design_version_id_for
from tests.integration._backup_damage import undeclared_database

# Kept here as part of the file-based backup harness API used by router tests.
store_owned_bytes = _store_owned_bytes


@dataclass
class BackupEnv:
    root: Path
    data_dir: Path
    backup_dir: Path
    db_file: Path
    engine: object

    def new_session(self) -> Session:
        return Session(self.engine)


def build_backup_env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[BackupEnv]:
    """Stand up a file-based vault under *tmp_path* and point the app at it."""
    data_dir = tmp_path / "files"
    thumb_dir = tmp_path / "thumbs"
    backup_dir = tmp_path / "backups"
    db_dir = tmp_path / "db"
    for directory in (data_dir, thumb_dir, backup_dir, db_dir):
        directory.mkdir(parents=True, exist_ok=True)
    # Tests intentionally provision the same durable binding that production
    # startup requires.  The adapter must not enroll a markerless root merely
    # because a test happened to create the directory.
    for role, root in (("data", data_dir), ("thumb", thumb_dir)):
        (root / ".printstash-storage-root.json").write_text(
            json.dumps({"format": 1, "installation": "a" * 64, "role": role}),
            encoding="utf-8",
        )
    db_file = db_dir / "vault.sqlite"
    db_url = f"sqlite:///{db_file}"

    _overlay.update(
        {
            "storage_backend": "local",
            "data_dir": data_dir,
            "thumb_dir": thumb_dir,
            "backup_dir": backup_dir,
            "db_url": db_url,
            "storage_identity": "a" * 64,
        }
    )

    create_vault_database(db_file)
    engine = create_engine(db_url, connect_args={"check_same_thread": False})
    event.listen(engine, "connect", _set_sqlite_pragmas)
    override_session_factory(SQLiteSessionFactory(engine))

    # The composition root binds storage after applying the overlay; this is the
    # equivalent isolated composition.
    storage_runtime.bind_backend(storage_local.LocalStorageBackend())
    monkeypatch.setattr(backup_targets, "_backup_s3", None, raising=False)
    # A real restore waits a grace period for in-flight jobs; tests need not pay it.
    monkeypatch.setattr(backup_restore, "_RESTORE_GRACE_PERIOD_S", 0)
    # A test may intentionally leave a durable journal behind to model a
    # crash.  Each isolated file-based vault must start with a fresh process
    # gate; the journal itself remains the authority within that vault.
    backup_maintenance._restore_gate.clear()

    try:
        yield BackupEnv(
            root=tmp_path,
            data_dir=data_dir,
            backup_dir=backup_dir,
            db_file=db_file,
            engine=engine,
        )
    finally:
        backup_maintenance._restore_gate.clear()
        engine.dispose()


def seed_model_with_blob(
    env: BackupEnv, *, name: str, content: bytes
) -> tuple[int, str]:
    """Create a Model + File row and write the blob. Returns ``(model_id, key)``."""
    slug = name.lower().replace(" ", "-")
    key = get_backend().blob_key(slug, 1, f"{slug}.stl")
    get_backend().write_bytes(content, key)

    sha = hashlib.sha256(content).hexdigest()
    with env.new_session() as session:
        model = Model(name=name, slug=slug, hash=sha)
        session.add(model)
        session.commit()
        session.refresh(model)
        session.add(
            File(
                model_id=model.id,
                design_version_id=design_version_id_for(session, model),
                path=key,
                original_filename=f"{slug}.stl",
                file_type=FileType.STL,
                version=1,
                size_bytes=len(content),
                sha256=sha,
            )
        )
        session.commit()
        return model.id, key


def read_model_names(env: BackupEnv) -> list[str]:
    """Read model names through a fresh engine after a database restore."""
    engine = create_engine(
        f"sqlite:///{env.db_file}", connect_args={"check_same_thread": False}
    )
    try:
        with Session(engine) as session:
            return [model.name for model in session.exec(select(Model)).all()]
    finally:
        engine.dispose()


def seed_document_with_blob(env: BackupEnv, *, name: str, content: bytes) -> str:
    """Create a binary Document row and write its blob. Returns the storage key."""
    with env.new_session() as session:
        doc = Document(name=name, kind=DocumentKind.PDF)
        session.add(doc)
        session.commit()
        session.refresh(doc)
        key = get_backend().document_file_key(doc.id, name)
        get_backend().write_bytes(content, key)
        doc.filename = name
        doc.size_bytes = len(content)
        session.add(doc)
        session.commit()
        return key


def backup_admin_headers(
    env: BackupEnv, *, username: str = "backup-admin"
) -> dict[str, str]:
    """A superuser inside the harness's own database, with bearer headers."""
    with env.new_session() as session:
        user = User(
            username=username,
            hashed_password=hash_password("Password123"),
            is_active=True,
            is_superuser=True,
        )
        session.add(user)
        session.commit()
        session.refresh(user)
        token = create_access_token(user.id, user.username, scope="admin")
    return {"Authorization": f"Bearer {token}"}


def user_headers_in_env(
    env: BackupEnv, *, username: str = "backup-operator"
) -> dict[str, str]:
    """A signed-in non-superuser inside the harness's own database."""
    with env.new_session() as session:
        user = User(
            username=username,
            hashed_password=hash_password("Password123"),
            is_active=True,
            is_superuser=False,
        )
        session.add(user)
        session.commit()
        session.refresh(user)
        token = create_access_token(user.id, user.username, scope="write")
    return {"Authorization": f"Bearer {token}"}


def archive_from_revision(env: BackupEnv, backup: BackupMeta, revision: str) -> None:
    """Give the archive the database an older release would have written."""

    def downgrade(database: Path) -> None:
        config = _alembic_config(f"sqlite:///{database}")
        command.stamp(config, "head")
        command.downgrade(config, revision)

    change_archived_database(env, backup, downgrade)


def change_archived_database(
    env: BackupEnv, backup: BackupMeta, change: Callable[[Path], None]
) -> None:
    """Edit the database inside an archive this installation owns."""
    archive = Path(backup.path)
    database = env.root / "archived.sqlite"
    with tarfile.open(archive, mode="r:gz") as source:
        members = [
            (member, stream.read())
            for member in source.getmembers()
            if (stream := source.extractfile(member)) is not None
        ]
    database.write_bytes(
        next(data for member, data in members if member.name == "db.sqlite3")
    )
    change(database)
    output = io.BytesIO()
    with tarfile.open(fileobj=output, mode="w:gz") as destination:
        for member, data in members:
            payload = database.read_bytes() if member.name == "db.sqlite3" else data
            member.size = len(payload)
            destination.addfile(member, io.BytesIO(payload))
    with env.new_session() as session:
        replace_owned_bytes(
            session,
            storage_local.LocalStorageBackend(),
            str(archive),
            undeclared_database(output.getvalue()),
            object_kind="backup",
        )
        session.commit()
