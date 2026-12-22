"""Collision preflight preserves all destination bytes and recovery evidence."""

import hashlib
import io
import os
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from functools import cache
from pathlib import Path
from unittest.mock import patch

import pytest

from app.modules.backups.backup import (
    creation,
    restore,
    restore_blobs,
    restore_journal,
    restore_staging,
)
from app.modules.storage.storage_backend import local
from app.modules.storage.storage_backend.runtime import get_backend
from app.runtime.maintenance import RestoreConflictError
from tests.integration._backup_harness import BackupEnv, seed_model_with_blob

_scanned: list[Path] | None = None


@cache
def _hear_directory_scans() -> None:
    """An audit hook cannot be removed, so there is one and it is mostly deaf."""

    def hear(event: str, arguments: tuple[object, ...]) -> None:
        if _scanned is not None and event in {"os.scandir", "os.listdir"}:
            _scanned.append(Path(os.fsdecode(arguments[0])))

    sys.addaudithook(hear)


@contextmanager
def _directory_scans() -> Iterator[list[Path]]:
    global _scanned
    _hear_directory_scans()
    _scanned = scans = []
    try:
        yield scans
    finally:
        _scanned = None


@contextmanager
def _bytes_read_from(journal: Path) -> Iterator[list[int]]:
    """The size of each read of the journal, by descriptor or by file object."""
    sizes: list[int] = []
    real_open, real_read, real_pread = io.open, os.read, os.pread

    class Counted(io.FileIO):
        def read(self, size: int | None = -1, /) -> bytes:
            data = super().read(size)
            sizes.append(len(data))
            return data

        def readinto(self, buffer, /) -> int:
            count = super().readinto(buffer)
            sizes.append(count)
            return count

    def open_file(file, mode="r", buffering=-1, *args, **options):
        if file != journal or mode != "rb":
            return real_open(file, mode, buffering, *args, **options)
        raw = Counted(file)
        return raw if buffering == 0 else io.BufferedReader(raw)

    def counted(real):
        def read(fd, *arguments):
            data = real(fd, *arguments)
            if os.path.samestat(os.fstat(fd), journal.stat()):
                sizes.append(len(data))
            return data

        return read

    with (
        patch.object(io, "open", open_file),
        patch.multiple(os, read=counted(real_read), pread=counted(real_pread)),
    ):
        yield sizes


class _Publication:
    """A restore of some files into one folder, at the step that writes them."""

    def __init__(self, env: BackupEnv, files: int) -> None:
        self.folder = env.data_dir / f"{files}-files"
        self.journal = env.backup_dir / f".restore-{files}.journal"
        staging = env.root / f"staged-{files}"
        staging.mkdir()
        content = b"solid"
        self.blobs = []
        for number in range(files):
            staged = staging / str(number)
            staged.write_bytes(content)
            key = str(self.folder / f"{number}.stl")
            self.blobs.append(
                restore_staging.StagedBlob(
                    key=key,
                    path=staged,
                    size=len(content),
                    sha256=hashlib.sha256(content).hexdigest(),
                    namespace=get_backend().namespace_for(key),
                )
            )

    def keep_the_files(self) -> None:
        """The vault still has every file, so the restore adopts them."""
        for blob in self.blobs:
            get_backend().write_bytes(blob.path.read_bytes(), blob.key)

    def publish(self) -> None:
        state = restore_journal.prepare_restore_journal(
            self.journal,
            backup_id=self.folder.name,
            archive_sha256="b" * 64,
            blobs=self.blobs,
        )
        restore_blobs.apply_staged_blobs(
            self.blobs,
            self.folder,
            journal_path=self.journal,
            journal_state=state,
        )

    def die_with_every_intent_pending(self, monkeypatch: pytest.MonkeyPatch) -> None:
        def die(*_arguments: object) -> None:
            raise KeyboardInterrupt

        with monkeypatch.context() as dying:
            dying.setattr(restore_blobs, "_adopt_restored_blob", die)
            with pytest.raises(KeyboardInterrupt):
                self.publish()

    def finish(self) -> None:
        self.journal.unlink()


class TestRestoreOfALargeLibrary:
    """The whole installation waits in maintenance while these files are written."""

    def test_reads_the_journal_in_proportion_to_the_files(
        self, backup_env: BackupEnv
    ) -> None:
        read_per_file = {}
        for files in (10, 80):
            publication = _Publication(backup_env, files)
            with _bytes_read_from(publication.journal) as sizes:
                publication.publish()
                restore_journal.load_restore_journal(publication.journal)
            assert sum(sizes) >= publication.journal.stat().st_size
            read_per_file[files] = sum(sizes) / files
            publication.finish()

        assert read_per_file[80] < 1.5 * read_per_file[10]

    @pytest.mark.parametrize("files", [10, 80])
    def test_a_retry_sweeps_a_shared_folder_once(
        self, backup_env: BackupEnv, monkeypatch: pytest.MonkeyPatch, files: int
    ) -> None:
        publication = _Publication(backup_env, files)
        publication.keep_the_files()
        publication.die_with_every_intent_pending(monkeypatch)

        with _directory_scans() as scans:
            publication.publish()

        assert scans.count(publication.folder) == 1

    @pytest.mark.parametrize("kept", [True, False], ids=["adopted", "created"])
    def test_a_first_restore_sweeps_nothing(
        self, backup_env: BackupEnv, kept: bool
    ) -> None:
        publication = _Publication(backup_env, 10)
        if kept:
            publication.keep_the_files()

        with _directory_scans() as scans:
            publication.publish()

        assert publication.folder not in scans


class TestCollisionPreflight:
    @pytest.mark.parametrize("case", ["duplicate", "changed-bytes", "wrong-intent"])
    def test_rejects_conflicts_before_publication(self, backup_env, tmp_path, case):
        backend = get_backend()
        key = str(backup_env.data_dir / "part.stl")
        staged = tmp_path / "part.stl"
        staged.write_bytes(b"restored")
        blob = restore_staging.StagedBlob(
            key=key,
            path=staged,
            size=8,
            sha256=hashlib.sha256(b"restored").hexdigest(),
            namespace=backend.namespace_for(key),
        )
        journal = restore_journal.RestoreJournalState({}, {}, {}, {})
        blobs = [blob, blob] if case == "duplicate" else [blob]
        if case != "duplicate":
            backend.write_bytes(b"operator bytes", key)
        if case == "wrong-intent":
            journal = restore_journal.RestoreJournalState(
                started={},
                intents={key: {"sha256": "wrong"}},
                published={},
                generations={},
            )
        with pytest.raises(RestoreConflictError):
            restore_blobs.apply_staged_blobs(
                blobs,
                tmp_path / "rollback",
                journal_path=tmp_path / ".restore-backup.journal",
                journal_state=journal,
            )
        assert staged.read_bytes() == b"restored"
        assert backend.exists(key) is (case != "duplicate")
        if case != "duplicate":
            assert b"".join(backend.stream_chunks(key)) == b"operator bytes"


class TestInterruptedPublication:
    def test_recovery_removes_the_partial_copy_it_replaces(
        self, backup_env: BackupEnv, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _, key = seed_model_with_blob(backup_env, name="Bracket", content=b"solid")
        backup_id = creation.create_backup().id
        blob = Path(key)
        blob.unlink()

        def die(*_args: object, **_options: object) -> None:
            (blob.parent / ".printstash-create-dead").write_bytes(b"so")
            raise KeyboardInterrupt

        with monkeypatch.context() as dying:
            dying.setattr(local, "publish_staged_file", die)
            with pytest.raises(KeyboardInterrupt):
                restore.restore_backup(backup_id)

        restore.restore_backup(backup_id)

        assert blob.read_bytes() == b"solid"
        assert list(blob.parent.iterdir()) == [blob]
