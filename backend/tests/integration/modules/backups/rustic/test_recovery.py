"""A snapshot export stays private, whole and available until its restore settles.

A regenerated export can differ in every byte, so an interrupted restore can only
finish from the exact file its journal began with.
"""

from __future__ import annotations

import gzip
import hashlib
import io
import json
import os
import sqlite3
import stat
import tarfile
from contextlib import closing
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.core.cancellation import OperationCancelled, cancellation_scope
from app.core.config import _overlay
from app.core.errors import OperationError
from app.modules.backups.backup import (
    adoption,
    catalogue,
    creation,
    restore,
    snapshot,
    verification,
)
from app.modules.backups.backup.recovery import inspect_restore_recovery
from app.modules.backups.rustic import bindings, exports, recovery
from app.modules.backups.rustic.cli import Repository, Rustic, RusticError
from app.runtime import maintenance
from app.runtime.maintenance import RestoreConflictError, restore_in_progress
from tests.integration._backup_harness import (
    BackupEnv,
    read_model_names,
    seed_model_with_blob,
)

REPOSITORY = Repository(location="/repository", password="secret", options={})
SNAPSHOT_ID = "5" * 64
MANIFEST = "manifest.json"
STL = b"solid bracket\n"
PREPARED_AT = datetime(2026, 1, 1, tzinfo=UTC)


@dataclass
class SnapshotSource(Rustic):
    """The two CLI calls recovery makes, over members held in memory.

    An archive lists its members as the pinned release does: sorted by name, with
    directory entries, so the manifest comes after the files.
    """

    members: dict[str, bytes]
    extra: list[tarfile.TarInfo] = field(default_factory=list)
    fails_with: BaseException | None = None
    bounds: list[int] = field(default_factory=list)
    calls: int = 0

    @property
    def digest(self) -> str:
        return hashlib.sha256(self.members[MANIFEST]).hexdigest()

    def manifest(self, repo: Repository, snapshot_id: str) -> bytes:
        self.calls += 1
        return self.members[MANIFEST]

    def export(
        self, repo: Repository, snapshot_id: str, path: Path, max_bytes: int
    ) -> None:
        self.bounds.append(max_bytes)
        with path.open("xb") as output:
            if self.fails_with is not None:
                output.write(b"partial")
                raise self.fails_with
            output.write(self.archive())

    def archive(self) -> bytes:
        output = io.BytesIO()
        with (
            gzip.GzipFile(fileobj=output, mode="wb", mtime=0) as container,
            tarfile.open(fileobj=container, mode="w") as tar,
        ):
            folder = tarfile.TarInfo("files")
            folder.type = tarfile.DIRTYPE
            tar.addfile(folder)
            for name in sorted(self.members):
                member = tarfile.TarInfo(name)
                member.size = len(self.members[name])
                tar.addfile(member, io.BytesIO(self.members[name]))
            for member in self.extra:
                tar.addfile(member, io.BytesIO(bytes(member.size)))
        return output.getvalue()

    def declare(self, **changes: object) -> None:
        manifest = {**json.loads(self.members[MANIFEST]), **changes}
        self.members[MANIFEST] = json.dumps(manifest).encode()

    def prepare(self, *, keep: bool = True) -> str | None:
        return recovery.prepare_export(
            self, REPOSITORY, SNAPSHOT_ID, self.digest, keep=keep
        )

    def prepared(self) -> str:
        export_id = self.prepare()
        assert export_id is not None
        return export_id


@pytest.fixture
def source(backup_env: BackupEnv) -> SnapshotSource:
    """A snapshot of a vault with one Model, taken before that vault changed."""
    seed_model_with_blob(backup_env, name="Bracket", content=STL)
    archive = Path(creation.create_backup().path)
    with tarfile.open(archive) as tar:
        members = {
            member.name: stream.read()
            for member in tar
            if (stream := tar.extractfile(member)) is not None
        }
    archive.unlink()
    return SnapshotSource(members)


def namespace(env: BackupEnv) -> Path:
    return env.backup_dir / ".rustic-exports"


def kept_exports(env: BackupEnv) -> set[str]:
    root = namespace(env)
    if not root.exists():
        return set()
    return {path.name for path in root.iterdir() if path.is_dir()}


def at(monkeypatch: pytest.MonkeyPatch, later: timedelta) -> None:
    moment = PREPARED_AT + later
    monkeypatch.setattr(exports, "utcnow", lambda: moment)
    monkeypatch.setattr(recovery, "utcnow", lambda: moment)


@pytest.fixture(autouse=True)
def prepared_at(monkeypatch: pytest.MonkeyPatch) -> None:
    at(monkeypatch, timedelta())


def restart_process() -> None:
    maintenance.reset_for_tests()
    inspect_restore_recovery()


def die_at_swap(monkeypatch: pytest.MonkeyPatch, *, after: bool) -> None:
    swap = snapshot.restore_database_from_path

    def die(database: Path) -> None:
        if after:
            swap(database)
        raise KeyboardInterrupt

    monkeypatch.setattr(snapshot, "restore_database_from_path", die)


class TestInspectManifest:
    def test_returns_the_bytes_the_members_expand_to(
        self, source: SnapshotSource
    ) -> None:
        expanded = recovery.inspect_manifest(source.members[MANIFEST], source.digest)

        assert expanded == sum(map(len, source.members.values()))

    def test_refuses_a_manifest_other_than_the_recorded_one(
        self, source: SnapshotSource
    ) -> None:
        with pytest.raises(RusticError) as refused:
            recovery.inspect_manifest(source.members[MANIFEST], "0" * 64)

        assert refused.value.code == "rustic_manifest_mismatch"

    @pytest.mark.parametrize(
        "changes",
        [
            pytest.param({"version": "4"}, id="newer-version"),
            pytest.param({"version": "1"}, id="version-without-evidence"),
            pytest.param({"database": None}, id="malformed-database"),
            pytest.param({"created_at": "yesterday"}, id="undated"),
            pytest.param({"file_count": 9}, id="wrong-file-count"),
            pytest.param({"analytics_telemetry": {"size": -1}}, id="bad-telemetry"),
        ],
    )
    def test_refuses_a_manifest_that_cannot_be_restored(
        self, source: SnapshotSource, changes: dict[str, object]
    ) -> None:
        source.declare(**changes)

        with pytest.raises(RusticError) as refused:
            recovery.inspect_manifest(source.members[MANIFEST], source.digest)

        assert refused.value.code == "rustic_manifest_invalid"

    @pytest.mark.parametrize("content", [b"", b"[]", b"{", b"\xff"], ids=repr)
    def test_refuses_content_that_is_no_manifest(
        self, backup_env: BackupEnv, content: bytes
    ) -> None:
        with pytest.raises(RusticError) as refused:
            recovery.inspect_manifest(content, hashlib.sha256(content).hexdigest())

        assert refused.value.code == "rustic_manifest_invalid"

    def test_refuses_a_manifest_that_omits_its_database(
        self, source: SnapshotSource
    ) -> None:
        manifest = json.loads(source.members[MANIFEST])
        del manifest["database"]
        source.members[MANIFEST] = json.dumps(manifest).encode()

        with pytest.raises(RusticError) as refused:
            recovery.inspect_manifest(source.members[MANIFEST], source.digest)

        assert refused.value.code == "rustic_manifest_invalid"

    def test_refuses_the_storage_of_another_installation(
        self, source: SnapshotSource
    ) -> None:
        source.members[MANIFEST] = source.members[MANIFEST].replace(
            b'"namespace": "', b'"namespace": "elsewhere'
        )
        manifest = json.loads(source.members[MANIFEST])
        source.declare(namespaces=[manifest["namespace"]])

        with pytest.raises(RusticError) as refused:
            recovery.inspect_manifest(source.members[MANIFEST], source.digest)

        assert refused.value.code == "rustic_storage_mismatch"


class TestPrepareExport:
    def test_keeps_a_private_verified_export(
        self, backup_env: BackupEnv, source: SnapshotSource
    ) -> None:
        export_id = source.prepared()

        path, filename = recovery.open_export(export_id)
        assert path.read_bytes() == source.archive()
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
        assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700
        assert stat.S_IMODE(namespace(backup_env).stat().st_mode) == 0o700
        assert filename.startswith("printstash-backup-")
        assert filename.endswith(".tar.gz")

    def test_leaves_nothing_when_only_verifying(
        self, backup_env: BackupEnv, source: SnapshotSource
    ) -> None:
        assert source.prepare(keep=False) is None

        assert source.bounds
        assert kept_exports(backup_env) == set()

    def test_gives_two_exports_of_one_snapshot_their_own_names(
        self, source: SnapshotSource
    ) -> None:
        opened = [recovery.open_export(source.prepared()) for _ in range(2)]

        assert len({path for path, _ in opened}) == 2
        assert len({name for _, name in opened}) == 2

    def test_bounds_the_dump_by_what_the_manifest_declares(
        self, source: SnapshotSource
    ) -> None:
        source.prepared()

        expanded = sum(map(len, source.members.values()))
        assert expanded < source.bounds[0] < expanded + 2 * 1024**2

    def test_is_not_a_backup_to_any_listing(
        self, backup_env: BackupEnv, source: SnapshotSource
    ) -> None:
        export = exports.load(source.prepared())

        assert catalogue.list_backup_sources() == []
        assert adoption.discover_unowned_local_backups() == []
        with pytest.raises(FileNotFoundError):
            restore.restore_backup(export.backup_id)

    @pytest.mark.parametrize(
        "snapshot_id", ["", "latest", "5" * 8, "5" * 65, "Z" * 64], ids=repr
    )
    def test_refuses_an_id_that_is_not_complete(
        self, source: SnapshotSource, snapshot_id: str
    ) -> None:
        with pytest.raises(RusticError) as refused:
            recovery.prepare_export(
                source, REPOSITORY, snapshot_id, source.digest, keep=True
            )

        assert refused.value.code == "rustic_snapshot_id_invalid"
        assert source.calls == 0

    @pytest.mark.parametrize(
        "damage",
        [
            "changed-file",
            "changed-database",
            "changed-manifest",
            "missing-file",
            "undeclared-file",
            "repeated-file",
            "link",
            "truncated",
            "not-an-archive",
        ],
    )
    def test_refuses_an_export_that_is_not_the_snapshot(
        self,
        backup_env: BackupEnv,
        source: SnapshotSource,
        monkeypatch: pytest.MonkeyPatch,
        damage: str,
    ) -> None:
        digest = source.digest
        manifest = source.members[MANIFEST]
        stl = next(name for name in source.members if name.startswith("files/"))
        dumped = SnapshotSource(dict(source.members))
        if damage == "changed-file":
            dumped.members[stl] = b"x" * len(STL)
        elif damage == "changed-database":
            database = dumped.members["db.sqlite3"]
            dumped.members["db.sqlite3"] = database[:-1] + bytes([database[-1] ^ 1])
        elif damage == "changed-manifest":
            dumped.members[MANIFEST] = manifest.replace(b"\n", b" ", 1)
        elif damage == "missing-file":
            del dumped.members[stl]
        elif damage == "undeclared-file":
            dumped.members["files/planted"] = b"planted"
        elif damage == "repeated-file":
            repeated = tarfile.TarInfo(stl)
            repeated.size = len(STL)
            dumped.extra.append(repeated)
        elif damage == "link":
            link = tarfile.TarInfo("files/link")
            link.type = tarfile.SYMTYPE
            link.linkname = "/etc/passwd"
            dumped.extra.append(link)
        payload = dumped.archive()
        if damage == "truncated":
            payload = payload[: len(payload) // 2]
        elif damage == "not-an-archive":
            payload = b"plain text"
        monkeypatch.setattr(source, "archive", lambda: payload)

        with pytest.raises(RusticError) as refused:
            recovery.prepare_export(source, REPOSITORY, SNAPSHOT_ID, digest, keep=True)

        assert refused.value.code == "rustic_export_invalid"
        assert kept_exports(backup_env) == set()

    @pytest.mark.parametrize(
        "failure",
        [RusticError("rustic_cancelled"), KeyboardInterrupt()],
        ids=["reported", "interrupted"],
    )
    def test_removes_the_partial_file_of_a_failed_dump(
        self, backup_env: BackupEnv, source: SnapshotSource, failure: BaseException
    ) -> None:
        source.fails_with = failure

        with pytest.raises(type(failure)) as raised:
            source.prepare()

        assert raised.value is failure
        assert kept_exports(backup_env) == set()

    def test_stops_verifying_when_the_job_is_withdrawn(
        self, backup_env: BackupEnv, source: SnapshotSource
    ) -> None:
        with cancellation_scope(lambda: True), pytest.raises(OperationCancelled):
            source.prepare()

        assert source.bounds
        assert kept_exports(backup_env) == set()

    def test_refuses_before_the_dump_when_the_disk_has_no_room(
        self,
        backup_env: BackupEnv,
        source: SnapshotSource,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setitem(_overlay, "storage_min_free_bytes", 2**60)

        with pytest.raises(OperationError, match="storage_capacity_exceeded"):
            source.prepare()

        assert source.bounds == []
        assert kept_exports(backup_env) == set()


class TestOpenExport:
    def test_a_download_outlives_the_expiry_it_started_before(
        self,
        backup_env: BackupEnv,
        source: SnapshotSource,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        export_id = source.prepared()
        at(monkeypatch, exports.EXPORT_LIFETIME - timedelta(minutes=1))
        path, _ = recovery.open_export(export_id)

        at(monkeypatch, exports.EXPORT_LIFETIME + timedelta(minutes=1))
        recovery.expire_exports()
        assert path.read_bytes() == source.archive()

        at(monkeypatch, exports.EXPORT_LIFETIME + exports.DOWNLOAD_LEASE)
        recovery.expire_exports()
        assert kept_exports(backup_env) == set()

    @pytest.mark.parametrize(
        "export_id", ["", "../../db", "0" * 32, "0" * 31, ".lock"], ids=repr
    )
    def test_refuses_an_id_that_names_no_export(
        self, backup_env: BackupEnv, export_id: str
    ) -> None:
        with pytest.raises(RusticError) as refused:
            recovery.open_export(export_id)

        assert refused.value.code == "rustic_export_not_found"

    def test_refuses_an_expired_export(
        self, source: SnapshotSource, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        export_id = source.prepared()
        at(monkeypatch, exports.EXPORT_LIFETIME)

        with pytest.raises(RusticError) as refused:
            recovery.open_export(export_id)

        assert refused.value.code == "rustic_export_expired"

    def test_refuses_an_export_that_lost_bytes(self, source: SnapshotSource) -> None:
        export_id = source.prepared()
        archive = exports.load(export_id).path
        os.truncate(archive, archive.stat().st_size - 1)

        with pytest.raises(RusticError) as refused:
            recovery.open_export(export_id)

        assert refused.value.code == "rustic_export_changed"


class TestRestoreExport:
    def test_recovers_the_snapshot_contents(
        self, backup_env: BackupEnv, source: SnapshotSource
    ) -> None:
        _, later = seed_model_with_blob(backup_env, name="Later", content=b"later\n")
        manifest = json.loads(source.members[MANIFEST])
        stl = Path(manifest["files"][0]["key"])
        stl.unlink()
        export_id = source.prepared()

        outcome = recovery.restore_export(export_id)

        assert outcome["restored_files"] == 1
        assert read_model_names(backup_env) == ["Bracket"]
        assert stl.read_bytes() == STL
        assert Path(later).exists()
        assert kept_exports(backup_env) == set()
        assert catalogue.list_backup_sources() == []
        assert not restore_in_progress()

    def test_leaves_no_receipt_of_the_removed_export(
        self, backup_env: BackupEnv, source: SnapshotSource
    ) -> None:
        recovery.restore_export(source.prepared())

        with closing(sqlite3.connect(backup_env.db_file)) as database:
            keys = [
                key
                for (key,) in database.execute("SELECT key FROM owned_storage_objects")
            ]
        assert not [key for key in keys if ".rustic-exports" in key]

    def test_pauses_repositories_in_the_database_it_swaps_in(
        self,
        backup_env: BackupEnv,
        source: SnapshotSource,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        paused: list[Path] = []
        swapped: list[Path] = []
        swap = snapshot.restore_database_from_path
        monkeypatch.setattr(bindings, "pause_restored_repositories", paused.append)
        monkeypatch.setattr(
            snapshot,
            "restore_database_from_path",
            lambda path: (swapped.append(path), swap(path)),
        )

        recovery.restore_export(source.prepared())

        assert paused == swapped != []

    def test_a_download_in_progress_keeps_the_restored_export(
        self, backup_env: BackupEnv, source: SnapshotSource
    ) -> None:
        export_id = source.prepared()
        path, _ = recovery.open_export(export_id)

        recovery.restore_export(export_id)

        assert path.read_bytes() == source.archive()
        with pytest.raises(RusticError) as refused:
            recovery.open_export(export_id)
        assert refused.value.code == "rustic_export_expired"

    @pytest.mark.parametrize("after", [False, True], ids=["before-swap", "after-swap"])
    @pytest.mark.parametrize("by_backup_id", [False, True], ids=["export", "backup-id"])
    def test_finishes_after_a_restart_from_the_same_bytes(
        self,
        backup_env: BackupEnv,
        source: SnapshotSource,
        monkeypatch: pytest.MonkeyPatch,
        after: bool,
        by_backup_id: bool,
    ) -> None:
        seed_model_with_blob(backup_env, name="Later", content=b"later\n")
        export_id = source.prepared()
        backup_id = exports.load(export_id).backup_id
        with monkeypatch.context() as dying:
            die_at_swap(dying, after=after)
            with pytest.raises(KeyboardInterrupt):
                recovery.restore_export(export_id)
        restart_process()
        assert restore_in_progress()
        at(monkeypatch, 10 * exports.EXPORT_LIFETIME)
        recovery.expire_exports()

        if by_backup_id:
            restore.restore_backup(backup_id)
        else:
            recovery.restore_export(export_id)

        assert read_model_names(backup_env) == ["Bracket"]
        assert not restore_in_progress()
        assert len(source.bounds) == 1
        assert kept_exports(backup_env) == set()

    def test_retries_a_failure_before_the_swap_without_another_dump(
        self,
        backup_env: BackupEnv,
        source: SnapshotSource,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        seed_model_with_blob(backup_env, name="Later", content=b"later\n")
        export_id = source.prepared()

        def fail(_database: Path) -> None:
            raise RuntimeError("disk error")

        with monkeypatch.context() as failing:
            failing.setattr(bindings, "pause_restored_repositories", fail)
            with pytest.raises(RuntimeError, match="disk error"):
                recovery.restore_export(export_id)
        assert set(read_model_names(backup_env)) == {"Bracket", "Later"}

        restart_process()
        recovery.restore_export(export_id)

        assert read_model_names(backup_env) == ["Bracket"]
        assert len(source.bounds) == 1

    @pytest.mark.parametrize("moment", ["before-fetch", "after-staging"])
    def test_refuses_changed_bytes_before_anything_live_moves(
        self,
        backup_env: BackupEnv,
        source: SnapshotSource,
        monkeypatch: pytest.MonkeyPatch,
        moment: str,
    ) -> None:
        seed_model_with_blob(backup_env, name="Later", content=b"later\n")
        export_id = source.prepared()
        archive = exports.load(export_id).path

        def flip_a_bit() -> None:
            content = bytearray(archive.read_bytes())
            content[4] ^= 1
            archive.write_bytes(content)

        if moment == "before-fetch":
            flip_a_bit()
        else:
            validate = snapshot.validate_sqlite_snapshot
            monkeypatch.setattr(
                snapshot,
                "validate_sqlite_snapshot",
                lambda path: (validate(path), flip_a_bit()),
            )

        with pytest.raises(RestoreConflictError, match="rustic_export_changed"):
            recovery.restore_export(export_id)

        assert set(read_model_names(backup_env)) == {"Bracket", "Later"}
        assert not restore_in_progress()

    def test_refuses_an_expired_export_with_no_restore_to_finish(
        self,
        backup_env: BackupEnv,
        source: SnapshotSource,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        export_id = source.prepared()
        at(monkeypatch, exports.EXPORT_LIFETIME)

        with pytest.raises(RusticError) as refused:
            recovery.restore_export(export_id)

        assert refused.value.code == "rustic_export_expired"


class TestOfferedExports:
    def test_offers_the_newest_export_first(
        self, source: SnapshotSource, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        older = source.prepared()
        at(monkeypatch, timedelta(minutes=1))
        newer = source.prepared()

        offered = recovery.offered_exports()

        assert [offer.export.id for offer in offered] == [newer, older]
        assert not any(offer.interrupted for offer in offered)

    def test_stops_offering_an_export_when_it_expires(
        self, source: SnapshotSource, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        source.prepared()
        at(monkeypatch, exports.EXPORT_LIFETIME - timedelta(seconds=1))
        assert len(recovery.offered_exports()) == 1

        at(monkeypatch, exports.EXPORT_LIFETIME)

        assert recovery.offered_exports() == []

    def test_writes_nothing_before_the_first_export(
        self, backup_env: BackupEnv
    ) -> None:
        assert recovery.offered_exports() == []

        assert not namespace(backup_env).exists()

    def test_does_not_offer_an_export_that_lost_bytes(
        self, source: SnapshotSource
    ) -> None:
        archive = exports.load(source.prepared()).path
        os.truncate(archive, archive.stat().st_size - 1)

        assert recovery.offered_exports() == []

    @pytest.mark.parametrize("after", [False, True], ids=["before-swap", "after-swap"])
    def test_offers_only_the_export_of_an_interrupted_restore(
        self,
        source: SnapshotSource,
        monkeypatch: pytest.MonkeyPatch,
        after: bool,
    ) -> None:
        interrupted = source.prepared()
        source.prepared()
        with monkeypatch.context() as dying:
            die_at_swap(dying, after=after)
            with pytest.raises(KeyboardInterrupt):
                recovery.restore_export(interrupted)
        restart_process()
        at(monkeypatch, 10 * exports.EXPORT_LIFETIME)

        (offer,) = recovery.offered_exports()

        assert offer.export.id == interrupted
        assert offer.interrupted

    def test_offers_nothing_while_another_backup_must_be_recovered(
        self, source: SnapshotSource, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        source.prepared()
        backup = creation.create_backup()
        with monkeypatch.context() as dying:
            die_at_swap(dying, after=False)
            with pytest.raises(KeyboardInterrupt):
                restore.restore_backup(backup.id)
        restart_process()

        assert recovery.offered_exports() == []


class TestExpireExports:
    def test_does_nothing_before_the_first_export(self, backup_env: BackupEnv) -> None:
        recovery.expire_exports()

        assert not namespace(backup_env).exists()

    def test_removes_only_unclaimed_exports(
        self,
        backup_env: BackupEnv,
        source: SnapshotSource,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        source.prepared()
        at(monkeypatch, exports.EXPORT_LIFETIME)
        fresh = source.prepared()
        abandoned = namespace(backup_env) / ("a" * 32)
        abandoned.mkdir()
        (abandoned / "archive.tar.gz").write_bytes(b"partial")
        unrelated = namespace(backup_env) / "operator-notes"
        unrelated.mkdir()

        recovery.expire_exports()

        assert kept_exports(backup_env) == {fresh, "operator-notes"}

    def test_keeps_an_export_while_a_removed_journal_may_still_return(
        self,
        backup_env: BackupEnv,
        source: SnapshotSource,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        export_id = source.prepared()
        sync = exports.fsync_directory

        def unsynced(path: Path) -> None:
            if path == backup_env.backup_dir:
                raise OSError("disk error")
            sync(path)

        with monkeypatch.context() as failing:
            failing.setattr(exports, "fsync_directory", unsynced)
            recovery.restore_export(export_id)
            recovery.expire_exports()
        assert kept_exports(backup_env) == {export_id}

        recovery.expire_exports()
        assert kept_exports(backup_env) == set()

    def test_removes_a_receipt_write_that_a_crash_cut_short(
        self, backup_env: BackupEnv, source: SnapshotSource
    ) -> None:
        export_id = source.prepared()
        torn = namespace(backup_env) / export_id / (".receipt.json." + "a" * 32)
        torn.write_bytes(b"{")

        recovery.expire_exports()

        assert not torn.exists()
        assert exports.load(export_id).path.exists()

    def test_goes_on_past_an_export_it_cannot_remove(
        self,
        backup_env: BackupEnv,
        source: SnapshotSource,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        stuck, _ = sorted([source.prepared(), source.prepared()])
        at(monkeypatch, exports.EXPORT_LIFETIME)
        remove = exports.shutil.rmtree

        def refuse_one(path: Path) -> None:
            if path.name == stuck:
                raise PermissionError("read-only")
            remove(path)

        monkeypatch.setattr(exports.shutil, "rmtree", refuse_one)

        recovery.expire_exports()

        assert kept_exports(backup_env) == {stuck}


class TestVerifyBackup:
    def test_reads_an_unordered_archive_a_bounded_number_of_times(
        self, backup_env: BackupEnv, source: SnapshotSource
    ) -> None:
        manifest = json.loads(source.members[MANIFEST])
        (entry,) = manifest["files"]
        content = os.urandom(200_000)
        files = []
        for index in range(12):
            name = f"files/{index:08d}"
            source.members[name] = content
            files.append(
                entry
                | {
                    "member": name,
                    "arc": name,
                    "key": f"{entry['key']}-{index}",
                    "size": len(content),
                    "sha256": hashlib.sha256(content).hexdigest(),
                }
            )
        del source.members[entry["member"]]
        source.declare(files=files[::-1], file_count=len(files))
        archive = backup_env.root / "unordered.tar.gz"
        archive.write_bytes(source.archive())
        read = SimpleNamespace(size=0)

        def count(size: int) -> None:
            read.size += size

        judged = verification.verify_backup(
            "unordered", archive_path=archive, record_audit=False, progress=count
        )

        assert judged.valid
        assert read.size < 8 * archive.stat().st_size
