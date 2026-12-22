"""An upload interrupted by an upgrade is settled by the release that finds it.

A reservation left pending by 0.17.1 names an archive whose manifest declares no
database. That archive is sound, and blocking it takes a good backup away from the
operator for good. ``test_opendal.py`` holds the same cases for its transport.
"""

from __future__ import annotations

import pytest

from app.db.models import OwnedStorageObject, StorageObjectState
from app.modules.backups.backup.publications import reconcile_backup_publications
from tests.integration._backup_damage import (
    CONTRADICTED_DATABASE,
    Damage,
    undeclared_database,
)
from tests.integration._backup_harness import BackupEnv


class TestInterruptedS3Upload:
    @pytest.fixture
    def interrupted(self, remote_archive):
        """The object arrived, and the process stopped before recording it."""

        def leave(content: bytes):
            archive = remote_archive(
                content, state=StorageObjectState.PENDING, etag=None
            )
            archive.stub.add_response(
                "head_object",
                archive.response(),
                {"Bucket": archive.target.bucket, "Key": archive.meta.path},
            )
            archive.get()
            return archive

        return leave

    def test_an_archive_older_than_the_declaration_is_committed(
        self, backup_env: BackupEnv, archive_bytes: bytes, interrupted
    ) -> None:
        archive = interrupted(undeclared_database(archive_bytes))
        archive.head()

        reconcile_backup_publications(ownership_id=archive.row_id)

        with backup_env.new_session() as session:
            row = session.get_one(OwnedStorageObject, archive.row_id)
            assert row.state is StorageObjectState.COMMITTED

    @pytest.mark.parametrize(
        "damage", CONTRADICTED_DATABASE.values(), ids=CONTRADICTED_DATABASE
    )
    def test_a_database_the_manifest_contradicts_is_blocked(
        self, backup_env: BackupEnv, archive_bytes: bytes, interrupted, damage: Damage
    ) -> None:
        archive = interrupted(damage(archive_bytes))

        reconcile_backup_publications(ownership_id=archive.row_id)

        with backup_env.new_session() as session:
            row = session.get_one(OwnedStorageObject, archive.row_id)
            assert row.state is StorageObjectState.BLOCKED
