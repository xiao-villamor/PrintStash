"""Each journal operation writes one transition that the loader accepts."""

from pathlib import Path

import pytest

from app.modules.backups.backup import restore_journal
from app.modules.backups.backup.restore_journal import (
    AppliedBlob,
    RestoreJournalState,
)
from app.modules.backups.backup.restore_staging import StagedBlob
from app.modules.storage.storage_backend.contracts import CreationReceipt
from app.runtime.maintenance import RestoreConflictError

_NAMESPACE = "local"
_BLOB = StagedBlob("files/a", Path("a"), 1, "a" * 64, _NAMESPACE)


@pytest.fixture
def journal(tmp_path) -> tuple[Path, RestoreJournalState]:
    path = tmp_path / ".restore-backup.journal"
    state = restore_journal.prepare_restore_journal(
        path, backup_id="backup", archive_sha256="b" * 64, blobs=[_BLOB]
    )
    return path, state


def _applied(generation: int) -> AppliedBlob:
    receipt = CreationReceipt(
        key=_BLOB.key, size=1, token="token", backend="local", namespace=_NAMESPACE
    )
    return AppliedBlob(_BLOB.key, receipt, _BLOB.sha256, generation)


class TestJournalOperations:
    def test_a_journal_read_back_equals_the_state_kept_in_memory(self, journal):
        path, state = journal

        restore_journal.record_cache_pin(path, state, Path("cache.tar.gz"))
        restore_journal.record_intent(path, state, _BLOB)
        restore_journal.record_publication(path, state, _applied(1))
        assert restore_journal.load_restore_journal(path) == state

        state = restore_journal.record_swap_intent(path, state)
        state = restore_journal.record_database_active(path, state)
        assert restore_journal.load_restore_journal(path) == state

    def test_a_retracted_file_is_announced_as_its_next_generation(self, journal):
        path, state = journal
        restore_journal.record_intent(path, state, _BLOB)
        restore_journal.record_publication(path, state, _applied(1))

        restore_journal.record_retraction(path, state, _BLOB.key, 1)
        assert not state.intends(_BLOB)
        restore_journal.record_intent(path, state, _BLOB)

        assert state.intends(_BLOB)
        assert state.generation_of(_BLOB.key) == 2
        assert restore_journal.load_restore_journal(path) == state

    def test_a_repeated_transition_is_written_once(self, journal):
        path, state = journal
        for _ in range(2):
            restore_journal.record_cache_pin(path, state, Path("cache.tar.gz"))
        for _ in range(2):
            state = restore_journal.record_swap_intent(path, state)
        for _ in range(2):
            state = restore_journal.record_database_active(path, state)

        assert len(path.read_bytes().splitlines()) == 4

    def test_a_finished_restore_leaves_no_journal(self, journal):
        path, state = journal
        state = restore_journal.record_swap_intent(path, state)
        state = restore_journal.record_database_active(path, state)

        restore_journal.finish_restore_journal(path, state)

        assert not path.exists()

    def test_a_journal_without_a_nonce_cannot_prove_a_marker(self):
        state = RestoreJournalState({"version": 1, "backup_id": "old"}, {}, {}, {})

        assert restore_journal.marker_is_active(state) is None

    def test_a_receipt_kept_for_other_bytes_is_refused(self, journal):
        path, state = journal
        restore_journal.record_intent(path, state, _BLOB)
        restore_journal.record_publication(path, state, _applied(1))
        event = state.published[_BLOB.key]
        other = StagedBlob(_BLOB.key, _BLOB.path, 1, "c" * 64, _NAMESPACE)

        assert restore_journal.published_receipt(event, _BLOB) == _applied(1).receipt
        with pytest.raises(RestoreConflictError, match="restore_journal_mismatch"):
            restore_journal.published_receipt(event, other)
