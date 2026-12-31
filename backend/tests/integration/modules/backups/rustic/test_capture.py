"""``capture`` seals one recovery point, or leaves nothing behind.

Rustic reads the tree for as long as the caller holds it, while the library
goes on changing.
"""

from __future__ import annotations

import errno
import fcntl
import hashlib
import json
import os
import tarfile
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path

import pytest
from pydantic import SecretStr
from sqlmodel import select

import app.modules.backups.rustic.capture as rustic_capture
from app.core.config import _overlay
from app.core.errors import OperationError
from app.core.telemetry_sampling import TelemetryInterval
from app.db.models import CapacityReservation, FileType
from app.modules.analytics.telemetry import append_duckdb, from_snapshot
from app.modules.backups.backup.archive_format import validate_created_archive
from app.modules.backups.backup.creation import create_backup
from app.modules.backups.backup.restore_staging import stage_restore_archive
from app.modules.backups.rustic.capture import capture
from app.modules.backups.rustic.cli import RusticError
from app.modules.storage import capacity_estimates
from app.modules.storage.storage_backend.local import LocalStorageBackend
from app.runtime.maintenance import (
    begin_destructive_operation,
    end_destructive_operation,
)
from tests.factories import build_file, build_model
from tests.integration._backup_harness import (
    BackupEnv,
    seed_document_with_blob,
    seed_model_with_blob,
)

CREATED_AT = datetime(2026, 1, 2, 3, 4, 5)
BACKUP_ID = "abcdef012345"


def _never() -> bool:
    return False


def _manifest(tree: Path) -> dict:
    return json.loads((tree / "manifest.json").read_bytes())


def _trees(env: BackupEnv) -> list[Path]:
    return list(env.backup_dir.glob(".printstash-capture-*"))


def _reserved(env: BackupEnv) -> dict[str, dict[str, int]]:
    with env.new_session() as session:
        return {
            row.operation_id: {
                item["role"]: item["required_bytes"]
                for item in json.loads(row.resources_json)
            }
            for row in session.exec(select(CapacityReservation))
            if json.loads(row.resources_json)
        }


@pytest.fixture
def telemetry(backup_env: BackupEnv, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(_overlay, "data_root", backup_env.root)
    monkeypatch.setitem(
        _overlay, "analytics_url", SecretStr("duckdb:///analytics.duckdb")
    )
    append_duckdb(
        backup_env.root / "analytics.duckdb",
        [from_snapshot(1, datetime(2026, 1, 1, tzinfo=UTC), None, None)],
        90,
        interval=TelemetryInterval.SECONDS_5,
    )


class TestCapture:
    def test_captures_a_tree_that_restore_admits(
        self, backup_env: BackupEnv, telemetry: None, tmp_path: Path
    ) -> None:
        _, widget = seed_model_with_blob(backup_env, name="Widget", content=b"widget")
        _, gadget = seed_model_with_blob(backup_env, name="Gadget", content=b"gadget")
        archive = tmp_path / "exported.tar.gz"
        staging = tmp_path / "staging"
        staging.mkdir()

        with capture(BACKUP_ID, CREATED_AT, _never) as captured:
            with tarfile.open(archive, "w:gz") as tar:
                for path in sorted(captured.path.iterdir(), reverse=True):
                    tar.add(path, arcname=path.name)

        validate_created_archive(archive)
        _, blobs, ledger = stage_restore_archive(archive, staging)
        assert {blob.key: blob.path.read_bytes() for blob in blobs} == {
            widget: b"widget",
            gadget: b"gadget",
        }
        assert ledger is not None

    def test_reports_the_sealed_manifest(self, backup_env: BackupEnv) -> None:
        seed_model_with_blob(backup_env, name="Widget", content=b"widget")

        with capture(BACKUP_ID, CREATED_AT, _never) as captured:
            content = (captured.path / "manifest.json").read_bytes()
            manifest = json.loads(content)
            payload = sum(
                path.stat().st_size
                for path in captured.path.rglob("*")
                if path.is_file() and path.name != "manifest.json"
            )

        assert captured.manifest_sha256 == hashlib.sha256(content).hexdigest()
        assert captured.file_count == manifest["file_count"] == 1
        assert captured.size_bytes == manifest["total_size_bytes"] == payload
        assert manifest["created_at"] == CREATED_AT.isoformat()

    def test_member_names_survive_library_changes(self, backup_env: BackupEnv) -> None:
        first = seed_document_with_blob(backup_env, name="b.pdf", content=b"b")

        with capture(BACKUP_ID, CREATED_AT, _never) as captured:
            before = {
                item["key"]: item["member"]
                for item in _manifest(captured.path)["files"]
            }
        seed_model_with_blob(backup_env, name="Added", content=b"added")
        with capture("fedcba543210", CREATED_AT, _never) as captured:
            after = {
                item["key"]: item["member"]
                for item in _manifest(captured.path)["files"]
            }

        assert len(after) == 2
        assert after[first] == before[first]

    def test_includes_the_telemetry_ledger(
        self, backup_env: BackupEnv, telemetry: None
    ) -> None:
        with capture(BACKUP_ID, CREATED_AT, _never) as captured:
            ledger = (captured.path / "printer-telemetry.jsonl").read_bytes()
            declared = _manifest(captured.path)["analytics_telemetry"]

        assert declared == {
            "size": len(ledger),
            "sha256": hashlib.sha256(ledger).hexdigest(),
            "rows": 1,
        }

    def test_leaves_out_external_originals(self, backup_env: BackupEnv) -> None:
        external = backup_env.root / "nas" / "linked.stl"
        external.parent.mkdir()
        external.write_bytes(b"user-owned")
        with backup_env.new_session() as session:
            build_file(
                session,
                build_model(session, name="Linked"),
                path=str(external),
                filename=external.name,
                file_type=FileType.STL,
                external=True,
                size_bytes=external.stat().st_size,
            )

        with capture(BACKUP_ID, CREATED_AT, _never) as captured:
            assert _manifest(captured.path)["files"] == []
            assert not (captured.path / "files").exists()

    def test_leaves_out_a_derivative_that_goes_during_the_copy(
        self, backup_env: BackupEnv, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        model_id, key = seed_model_with_blob(
            backup_env, name="Widget", content=b"widget"
        )
        thumbnail = LocalStorageBackend().thumbnail_key(model_id)
        Path(thumbnail).write_bytes(b"thumbnail")
        stream = LocalStorageBackend.stream_chunks

        def lose_the_thumbnail(
            backend: LocalStorageBackend, source: str, chunk_size: int = 1024 * 1024
        ) -> Iterator[bytes]:
            if source == thumbnail:
                Path(source).unlink()
            yield from stream(backend, source, chunk_size)

        monkeypatch.setattr(LocalStorageBackend, "stream_chunks", lose_the_thumbnail)

        with capture(BACKUP_ID, CREATED_AT, _never) as captured:
            keys = [item["key"] for item in _manifest(captured.path)["files"]]

        assert not Path(thumbnail).exists()
        assert keys == [key]

    def test_refuses_a_missing_original(self, backup_env: BackupEnv) -> None:
        _, key = seed_model_with_blob(backup_env, name="Widget", content=b"widget")
        Path(key).unlink()

        with (
            pytest.raises(RusticError, match="rustic_source_missing"),
            capture(BACKUP_ID, CREATED_AT, _never),
        ):
            pytest.fail("an incomplete recovery point was offered")

        assert _trees(backup_env) == []

    @pytest.mark.parametrize("damaged", [b"WIDGET", b"wid"], ids=["digest", "size"])
    def test_refuses_bytes_that_contradict_the_record(
        self, backup_env: BackupEnv, damaged: bytes
    ) -> None:
        _, key = seed_model_with_blob(backup_env, name="Widget", content=b"widget")
        Path(key).write_bytes(damaged)

        with (
            pytest.raises(RusticError, match="rustic_source_changed"),
            capture(BACKUP_ID, CREATED_AT, _never),
        ):
            pytest.fail("damaged bytes were offered as a recovery point")

        assert _trees(backup_env) == []

    def test_refuses_a_source_replaced_during_the_copy(
        self, backup_env: BackupEnv, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        key = seed_document_with_blob(backup_env, name="manual.pdf", content=b"before")
        stream = LocalStorageBackend.stream_chunks

        def replace_after_reading(
            backend: LocalStorageBackend, source: str, chunk_size: int = 1024 * 1024
        ) -> Iterator[bytes]:
            yield from stream(backend, source, chunk_size)
            Path(source).write_bytes(b"after!")
            os.utime(source, ns=(1, 1))

        monkeypatch.setattr(LocalStorageBackend, "stream_chunks", replace_after_reading)

        with (
            pytest.raises(RusticError, match="rustic_source_changed"),
            capture(BACKUP_ID, CREATED_AT, _never),
        ):
            pytest.fail("a changing file was offered as a recovery point")

        assert Path(key).read_bytes() == b"after!"
        assert _trees(backup_env) == []

    def test_retains_storage_only_while_copying(
        self, backup_env: BackupEnv, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        seed_model_with_blob(backup_env, name="Widget", content=b"widget")
        stream = LocalStorageBackend.stream_chunks
        admitted_during_copy: list[bool] = []

        def try_to_delete(
            backend: LocalStorageBackend, source: str, chunk_size: int = 1024 * 1024
        ) -> Iterator[bytes]:
            admitted_during_copy.append(begin_destructive_operation())
            yield from stream(backend, source, chunk_size)

        monkeypatch.setattr(LocalStorageBackend, "stream_chunks", try_to_delete)

        with capture(BACKUP_ID, CREATED_AT, _never):
            admitted_afterwards = begin_destructive_operation()
            if admitted_afterwards:
                end_destructive_operation()

        assert admitted_during_copy == [False]
        assert admitted_afterwards

    def test_tree_outlives_its_source(self, backup_env: BackupEnv) -> None:
        _, key = seed_model_with_blob(backup_env, name="Widget", content=b"widget")

        with capture(BACKUP_ID, CREATED_AT, _never) as captured:
            with Path(key).open("r+b") as live:
                live.write(b"WIDGET")
            Path(key).unlink()
            [entry] = _manifest(captured.path)["files"]
            copied = (captured.path / entry["member"]).read_bytes()

        assert copied == b"widget"

    def test_removes_the_tree_when_the_caller_fails(
        self, backup_env: BackupEnv
    ) -> None:
        with (
            pytest.raises(OSError, match="caller"),
            capture(BACKUP_ID, CREATED_AT, _never),
        ):
            raise OSError("caller")

        assert _trees(backup_env) == []
        assert _reserved(backup_env) == {}

    def test_stops_when_cancelled_beforehand(self, backup_env: BackupEnv) -> None:
        with (
            pytest.raises(RusticError, match="rustic_cancelled"),
            capture(BACKUP_ID, CREATED_AT, lambda: True),
        ):
            pytest.fail("a withdrawn capture was offered")

        assert _trees(backup_env) == []

    def test_stops_when_cancelled_during_a_file(
        self, backup_env: BackupEnv, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(rustic_capture, "_CANCEL_POLL_S", 0)
        seed_model_with_blob(backup_env, name="Widget", content=b"widget")
        started: list[Path] = []

        def withdrawn() -> bool:
            started.extend(
                path for tree in _trees(backup_env) for path in tree.glob("files/*/*")
            )
            return bool(started)

        with (
            pytest.raises(RusticError, match="rustic_cancelled"),
            capture(BACKUP_ID, CREATED_AT, withdrawn),
        ):
            pytest.fail("a withdrawn capture was offered")

        assert started
        assert _trees(backup_env) == []

    @pytest.mark.parametrize(
        ("number", "code"),
        [
            pytest.param(errno.ENOSPC, "rustic_storage_full", id="full"),
            pytest.param(errno.EDQUOT, "rustic_storage_full", id="quota"),
            pytest.param(errno.EIO, "rustic_capture_failed", id="unreadable"),
        ],
    )
    def test_reports_a_disk_failure_without_its_details(
        self,
        backup_env: BackupEnv,
        monkeypatch: pytest.MonkeyPatch,
        number: int,
        code: str,
    ) -> None:
        def fail(path: Path) -> None:
            raise OSError(number, os.strerror(number), str(path))

        monkeypatch.setattr(rustic_capture, "export_ledger", fail)

        with (
            pytest.raises(RusticError, match=f"^{code}$"),
            capture(BACKUP_ID, CREATED_AT, _never),
        ):
            pytest.fail("an incomplete recovery point was offered")

        assert _trees(backup_env) == []

    def test_denies_a_capture_without_room(
        self, backup_env: BackupEnv, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setitem(_overlay, "storage_min_free_bytes", 10**18)

        with (
            pytest.raises(OperationError, match="storage_capacity_exceeded"),
            capture(BACKUP_ID, CREATED_AT, _never),
        ):
            pytest.fail("a capture was staged without room")

        assert _trees(backup_env) == []

    def test_holds_its_reservation_until_the_tree_goes(
        self, backup_env: BackupEnv
    ) -> None:
        seed_model_with_blob(backup_env, name="Widget", content=b"widget")
        repository = backup_env.root / "repositories" / "disk"

        with capture(BACKUP_ID, CREATED_AT, _never, repository=repository) as captured:
            [reserved] = _reserved(backup_env).values()
            on_disk = sum(
                path.stat().st_size
                for path in captured.path.rglob("*")
                if path.is_file()
            )

        assert set(reserved) == {"snapshot staging", "snapshot repository"}
        assert min(reserved.values()) >= on_disk
        assert _reserved(backup_env) == {}

    def test_removes_the_tree_of_a_dead_capture(self, backup_env: BackupEnv) -> None:
        dead = backup_env.backup_dir / ".printstash-capture-dead"
        (dead / "files").mkdir(parents=True)
        (dead / "files" / "copy").write_bytes(b"library")

        with capture(BACKUP_ID, CREATED_AT, _never) as captured:
            assert _trees(backup_env) == [captured.path]

    def test_keeps_the_tree_of_a_live_capture(self, backup_env: BackupEnv) -> None:
        live = backup_env.backup_dir / ".printstash-capture-live"
        live.mkdir()
        descriptor = os.open(live, os.O_RDONLY)
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX)

            rustic_capture.discard_dead_captures()
        finally:
            os.close(descriptor)

        assert live.is_dir()

    def test_marks_its_own_tree_as_live(self, backup_env: BackupEnv) -> None:
        with capture(BACKUP_ID, CREATED_AT, _never) as captured:
            rustic_capture.discard_dead_captures()

            assert (captured.path / "manifest.json").is_file()


class TestSnapshotCaptureEstimate:
    def test_reserves_no_growth_for_a_remote_repository(
        self, backup_env: BackupEnv
    ) -> None:
        resources = capacity_estimates.snapshot_capture(10, 1, repository=None)

        assert [resource.role for resource in resources] == ["snapshot staging"]


class TestArchiveOnlyBackup:
    def test_never_stages_a_tree(self, backup_env: BackupEnv) -> None:
        seed_model_with_blob(backup_env, name="Widget", content=b"widget")
        observed: list[tuple[list[Path], set[str]]] = []

        create_backup(
            progress=lambda *args, **kwargs: observed.append(
                (
                    _trees(backup_env),
                    {
                        role
                        for roles in _reserved(backup_env).values()
                        for role in roles
                    },
                )
            )
        )

        assert observed
        assert all(
            seen == ([], {"backup build", "backup publication"}) for seen in observed
        )
