"""A misbehaving Rustic is never mistaken for a finished backup, or allowed to leak.

The executable here is a controlled stand-in that prints the pinned version and then
misbehaves on cue. The real release is exercised in ``tests/contract``.
"""

from __future__ import annotations

import json
import logging
import os
import sys
import tempfile
from collections.abc import Callable
from pathlib import Path

import pytest

from app.modules.backups.rustic import cli
from app.modules.backups.rustic.cli import Repository, Rustic, RusticError

PASSWORD = "not-a-real-password"
SECRET_KEY = "fake-secret-key"
SNAPSHOT_ID = "a" * 64
OTHER_ID = "b" * 64
TREE_ID = "c" * 64
SUMMARY = {"message_type": "summary", "snapshot_id": SNAPSHOT_ID}

PACKS = {"tpe": "pack", "count": 4, "size": 4_000}
FILES = [
    {"tpe": "key", "count": 1, "size": 363},
    {"tpe": "snapshot", "count": 1, "size": 625},
    {"tpe": "index", "count": 1, "size": 210},
    PACKS,
]

type FakeRustic = Callable[[str], Path]


def _record(**changes: object) -> dict[str, object]:
    return {
        "id": SNAPSHOT_ID,
        "tree": TREE_ID,
        "time": "2026-01-01T00:00:00.123456789+00:00",
        "tags": ["run:1"],
        "original": SNAPSHOT_ID,
        "summary": {"total_bytes_processed": 100, "data_added_packed": 50},
        **changes,
    }


def _report(files: object = FILES, **index: object) -> dict[str, object]:
    return {
        "files": {"repo": files},
        "index": {
            "blobs": [
                {"blob_type": "tree", "count": 2, "size": 80, "data_size": 145},
                {"blob_type": "data", "count": 29, "size": 3_300, "data_size": 9_000},
            ],
            "blobs_delete": [
                {"blob_type": "tree", "count": 2, "size": 100, "data_size": 200},
                {"blob_type": "data", "count": 5, "size": 400, "data_size": 900},
            ],
            "packs": [
                {"blob_type": "tree", "count": 1, "min_size": 93, "max_size": 93},
                {"blob_type": "data", "count": 1, "min_size": 900, "max_size": 900},
            ],
            "packs_delete": [
                {"blob_type": "tree", "count": 1, "min_size": 140, "max_size": 140},
                {"blob_type": "data", "count": 1, "min_size": 440, "max_size": 440},
            ],
            **index,
        },
    }


def _printing(*lines: object) -> str:
    text = "\n".join(
        line if isinstance(line, str) else json.dumps(line) for line in lines
    )
    return f"print({text!r})"


@pytest.fixture
def private(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    folder = tmp_path / "private"
    folder.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(folder))
    return folder


@pytest.fixture
def fake_rustic(
    tmp_path: Path, private: Path, monkeypatch: pytest.MonkeyPatch
) -> FakeRustic:
    """Install an executable that runs ``body`` for every repository command."""
    folder = tmp_path / "bin"
    folder.mkdir()
    monkeypatch.setenv("PATH", str(folder))

    def install(body: str) -> Path:
        executable = folder / "rustic"
        executable.write_text(
            f"#!{sys.executable} -IS\n"
            "import json, os, sys, time\n"
            f"out = {str(tmp_path)!r}\n"
            "args = sys.argv[1:]\n"
            "if args == ['--version']:\n"
            "    print('rustic v0.12.1')\n"
            "    raise SystemExit\n"
            f"{body}\n"
        )
        executable.chmod(0o755)
        return executable

    return install


@pytest.fixture
def repository(tmp_path: Path) -> Repository:
    return Repository(str(tmp_path / "repository"), PASSWORD, {})


@pytest.fixture
def s3_repository() -> Repository:
    return Repository(
        "opendal:s3",
        PASSWORD,
        {
            "bucket": "backups",
            "root": "printstash",
            "access_key_id": "fake-access",
            "secret_access_key": SECRET_KEY,
            "disable_config_load": "true",
            "disable_ec2_metadata": "true",
        },
    )


@pytest.fixture
def source(tmp_path: Path) -> Path:
    folder = tmp_path / "source"
    folder.mkdir()
    (folder / "manifest.json").write_text("{}")
    return folder


class TestVersion:
    @pytest.mark.parametrize(
        "answer",
        [
            pytest.param("rustic v0.12.1", id="amd64"),
            pytest.param("rustic 0.12.1", id="arm64"),
        ],
    )
    def test_accepts_the_pinned_release(
        self, fake_rustic: FakeRustic, answer: str
    ) -> None:
        executable = fake_rustic("")
        executable.write_text(executable.read_text().replace("rustic v0.12.1", answer))

        assert Rustic().version() == "0.12.1"

    def test_reports_a_missing_executable(
        self, private: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("PATH", str(private))

        with pytest.raises(RusticError) as failed:
            Rustic().version()

        assert failed.value.code == "rustic_unavailable"

    def test_reports_an_executable_for_another_platform(
        self, fake_rustic: FakeRustic
    ) -> None:
        fake_rustic("").write_bytes(b"\x7fELF not for this host")

        with pytest.raises(RusticError) as failed:
            Rustic().version()

        assert failed.value.code == "rustic_unavailable"

    @pytest.mark.parametrize(
        "answer",
        [
            pytest.param("rustic v0.12.10", id="longer"),
            pytest.param("rustic 0.12.0", id="older"),
            pytest.param("restic 0.12.1", id="another-program"),
            pytest.param("0.12.1", id="bare"),
        ],
    )
    def test_refuses_another_release_before_touching_a_repository(
        self,
        fake_rustic: FakeRustic,
        repository: Repository,
        tmp_path: Path,
        answer: str,
    ) -> None:
        executable = fake_rustic("open(out + '/touched', 'w')")
        executable.write_text(executable.read_text().replace("rustic v0.12.1", answer))

        with pytest.raises(RusticError) as failed:
            Rustic().identity(repository)

        assert failed.value.code == "rustic_version_unsupported"
        assert not (tmp_path / "touched").exists()


class TestIdentity:
    def test_passes_secrets_only_through_the_private_profile(
        self, fake_rustic: FakeRustic, s3_repository: Repository, tmp_path: Path
    ) -> None:
        fake_rustic(
            "json.dump({'args': args, 'env': dict(os.environ),"
            " 'profile': open(args[1] + '.toml').read()}, open(out + '/seen', 'w'))\n"
            f"print(json.dumps({{'id': {SNAPSHOT_ID!r}}}))"
        )

        Rustic().identity(s3_repository)

        seen = json.loads((tmp_path / "seen").read_text())
        assert PASSWORD in seen["profile"]
        assert SECRET_KEY in seen["profile"]
        assert PASSWORD not in json.dumps([seen["args"], seen["env"]])
        assert SECRET_KEY not in json.dumps([seen["args"], seen["env"]])

    def test_withholds_ambient_settings_from_the_child(
        self,
        fake_rustic: FakeRustic,
        repository: Repository,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "ambient")
        monkeypatch.setenv("RUSTIC_REPOSITORY", "/ambient")
        monkeypatch.setenv("OPENDAL_BUCKET", "ambient")
        monkeypatch.setenv("VAULT_SECRETS_KEY", "ambient")
        monkeypatch.setenv("SSL_CERT_FILE", "/certificates/private.pem")
        fake_rustic(
            "json.dump(dict(os.environ), open(out + '/seen', 'w'))\n"
            f"print(json.dumps({{'id': {SNAPSHOT_ID!r}}}))"
        )

        Rustic().identity(repository)

        seen = json.loads((tmp_path / "seen").read_text())
        assert seen.keys() == {"HOME", "TMPDIR", "TZ", "LC_ALL", "SSL_CERT_FILE"}

    def test_withholds_raw_output_from_the_failure(
        self,
        fake_rustic: FakeRustic,
        repository: Repository,
        private: Path,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        caplog.set_level(logging.DEBUG)
        fake_rustic(
            f"sys.stderr.write({PASSWORD!r} + ' refused (os error 5)')\nsys.exit(1)"
        )

        with pytest.raises(RusticError) as failed:
            Rustic().identity(repository)

        assert str(failed.value) == "rustic_repository_unavailable"
        assert PASSWORD not in caplog.text
        assert "system errors ['5']" in caplog.text
        assert list(private.iterdir()) == []

    def test_reports_a_full_disk(
        self, fake_rustic: FakeRustic, repository: Repository
    ) -> None:
        fake_rustic("sys.exit('No space left on device (os error 28)')")

        with pytest.raises(RusticError) as failed:
            Rustic().identity(repository)

        assert failed.value.code == "rustic_storage_full"

    @pytest.mark.parametrize(
        "answer",
        [
            pytest.param("", id="empty"),
            pytest.param("not json", id="text"),
            pytest.param('{"id":"043a37c9"}', id="short-id"),
            pytest.param('{"version":2}', id="no-id"),
        ],
    )
    def test_rejects_a_malformed_identity(
        self, fake_rustic: FakeRustic, repository: Repository, answer: str
    ) -> None:
        fake_rustic(_printing(answer))

        with pytest.raises(RusticError) as failed:
            Rustic().identity(repository)

        assert failed.value.code == "rustic_output_invalid"


class TestBackup:
    def test_reports_byte_progress(
        self, fake_rustic: FakeRustic, repository: Repository, source: Path
    ) -> None:
        fake_rustic(
            _printing(
                {"message_type": "status", "bytes_done": 0, "total_bytes": 100},
                {"message_type": "status", "bytes_done": 50, "total_bytes": 100},
                SUMMARY,
            )
        )
        reported: list[tuple[int, int]] = []

        Rustic(progress=lambda done, total: reported.append((done, total))).backup(
            repository, source, ("run:1",)
        )

        assert reported == [(0, 100), (50, 100)]

    @pytest.mark.parametrize(
        ("lines", "code"),
        [
            pytest.param([], "rustic_output_invalid", id="no-summary"),
            pytest.param([SUMMARY, SUMMARY], "rustic_output_invalid", id="two"),
            pytest.param(
                [{**SUMMARY, "snapshot_id": "aaaaaaaa"}],
                "rustic_output_invalid",
                id="short-id",
            ),
            pytest.param(["garbage", SUMMARY], "rustic_output_invalid", id="not-json"),
            pytest.param(["[]", SUMMARY], "rustic_output_invalid", id="not-an-event"),
            pytest.param(
                [{"message_type": "error"}, SUMMARY],
                "rustic_backup_incomplete",
                id="source-error",
            ),
        ],
    )
    def test_rejects_an_unproven_success(
        self,
        fake_rustic: FakeRustic,
        repository: Repository,
        source: Path,
        lines: list[object],
        code: str,
    ) -> None:
        fake_rustic(_printing(*lines))

        with pytest.raises(RusticError) as failed:
            Rustic().backup(repository, source, ("run:1",))

        assert failed.value.code == code

    def test_rejects_a_summary_followed_by_a_failure(
        self, fake_rustic: FakeRustic, repository: Repository, source: Path
    ) -> None:
        fake_rustic(f"{_printing(SUMMARY)}\nsys.exit(1)")

        with pytest.raises(RusticError) as failed:
            Rustic().backup(repository, source, ("run:1",))

        assert failed.value.code == "rustic_backup_failed"

    def test_never_runs_a_cancelled_operation(
        self,
        fake_rustic: FakeRustic,
        repository: Repository,
        source: Path,
        tmp_path: Path,
    ) -> None:
        fake_rustic("open(out + '/touched', 'w')")

        with pytest.raises(RusticError) as failed:
            Rustic(cancelled=lambda: True).backup(repository, source, ("run:1",))

        assert failed.value.code == "rustic_cancelled"
        assert not (tmp_path / "touched").exists()

    def test_removes_credentials_when_cancelled(
        self,
        fake_rustic: FakeRustic,
        repository: Repository,
        source: Path,
        tmp_path: Path,
        private: Path,
    ) -> None:
        fake_rustic("open(out + '/started', 'w')\ntime.sleep(600)")

        with pytest.raises(RusticError) as failed:
            Rustic(cancelled=(tmp_path / "started").exists).backup(
                repository, source, ("run:1",)
            )

        assert failed.value.code == "rustic_cancelled"
        assert list(private.iterdir()) == []


class TestSnapshots:
    def test_reads_an_empty_repository(
        self, fake_rustic: FakeRustic, repository: Repository
    ) -> None:
        fake_rustic(_printing([]))

        assert Rustic().snapshots(repository) == []

    def test_converts_the_capture_time_to_utc(
        self, fake_rustic: FakeRustic, repository: Repository
    ) -> None:
        record = _record(time="2026-01-01T01:30:00.123456789+02:00")
        fake_rustic(_printing([{"snapshots": [record]}]))

        (snapshot,) = Rustic().snapshots(repository)

        assert snapshot.time.isoformat() == "2025-12-31T23:30:00.123456"

    def test_accepts_a_snapshot_without_an_original(
        self, fake_rustic: FakeRustic, repository: Repository
    ) -> None:
        record = _record()
        del record["original"], record["tags"]
        fake_rustic(_printing([{"snapshots": [record]}]))

        (snapshot,) = Rustic().snapshots(repository)

        assert (snapshot.original, snapshot.tags) == (None, ())

    @pytest.mark.parametrize(
        "answer",
        [
            pytest.param("", id="empty"),
            pytest.param('[{"snapshots":[', id="truncated"),
            pytest.param([{"snapshots": [_record(id="aaaaaaaa")]}], id="short-id"),
            pytest.param(
                [{"snapshots": [_record(time="2026-01-01T00:00:00")]}], id="naive-time"
            ),
            pytest.param([{"snapshots": [_record(summary=None)]}], id="no-summary"),
        ],
    )
    def test_rejects_a_malformed_listing(
        self, fake_rustic: FakeRustic, repository: Repository, answer: object
    ) -> None:
        fake_rustic(_printing(answer))

        with pytest.raises(RusticError) as failed:
            Rustic().snapshots(repository)

        assert failed.value.code == "rustic_output_invalid"


class TestManifest:
    def test_bounds_the_buffered_answer(
        self,
        fake_rustic: FakeRustic,
        repository: Repository,
        monkeypatch: pytest.MonkeyPatch,
        private: Path,
    ) -> None:
        monkeypatch.setattr(cli, "MAX_MANIFEST_BYTES", 100)
        fake_rustic("while True: print('x' * 4096)")

        with pytest.raises(RusticError) as failed:
            Rustic().manifest(repository, SNAPSHOT_ID)

        assert failed.value.code == "rustic_output_too_large"
        assert list(private.iterdir()) == []


class TestExport:
    def test_accepts_an_archive_at_the_size_limit(
        self, fake_rustic: FakeRustic, repository: Repository, tmp_path: Path
    ) -> None:
        fake_rustic("sys.stdout.write('x' * 100)")
        archive = tmp_path / "export.tar.gz"

        Rustic().export(repository, SNAPSHOT_ID, archive, 100)

        assert archive.read_bytes() == b"x" * 100

    @pytest.mark.parametrize(
        ("body", "code"),
        [
            pytest.param(
                "print('partial', flush=True)\nsys.exit(1)",
                "rustic_export_failed",
                id="failed-midway",
            ),
            pytest.param("pass", "rustic_output_invalid", id="empty"),
            pytest.param(
                "sys.stdout.write('x' * 101)",
                "rustic_export_too_large",
                id="over-limit",
            ),
        ],
    )
    def test_removes_an_unfinished_archive(
        self,
        fake_rustic: FakeRustic,
        repository: Repository,
        tmp_path: Path,
        body: str,
        code: str,
    ) -> None:
        fake_rustic(body)
        archive = tmp_path / "export.tar.gz"

        with pytest.raises(RusticError) as failed:
            Rustic().export(repository, SNAPSHOT_ID, archive, 100)

        assert failed.value.code == code
        assert not archive.exists()

    def test_reports_a_full_disk(
        self, fake_rustic: FakeRustic, repository: Repository, tmp_path: Path
    ) -> None:
        fake_rustic("print('bytes')")
        archive = tmp_path / "export.tar.gz"

        def full(descriptor: int, _content: object) -> int:
            raise OSError(28, os.strerror(28))

        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(cli.os, "write", full)
            with pytest.raises(RusticError) as failed:
                Rustic().export(repository, SNAPSHOT_ID, archive, 100)

        assert failed.value.code == "rustic_storage_full"
        assert not archive.exists()


class TestCopy:
    @pytest.mark.parametrize(
        "present",
        [
            pytest.param([], id="absent"),
            pytest.param([_record(original=OTHER_ID)], id="another-original"),
            pytest.param([_record(tree=OTHER_ID)], id="another-content"),
        ],
    )
    def test_rejects_an_unconfirmed_copy(
        self,
        fake_rustic: FakeRustic,
        repository: Repository,
        tmp_path: Path,
        present: list[dict[str, object]],
    ) -> None:
        target = Repository(str(tmp_path / "replica"), PASSWORD, {})
        fake_rustic(
            "replica = '/replica' in open(args[1] + '.toml').read()\n"
            f"source = {json.dumps([{'snapshots': [_record()]}])!r}\n"
            f"copied = {json.dumps([{'snapshots': present}])!r}\n"
            "if 'cat' in args: print(json.dumps({'id': ('a', 'b')[replica] * 64}))\n"
            "if 'snapshots' in args: print(copied if replica else source)"
        )

        with pytest.raises(RusticError) as failed:
            Rustic().copy(repository, target, SNAPSHOT_ID)

        assert failed.value.code == "rustic_copy_unconfirmed"


class TestForget:
    def test_rejects_an_unconfirmed_removal(
        self, fake_rustic: FakeRustic, repository: Repository
    ) -> None:
        fake_rustic(_printing([{"snapshots": [_record()]}]))

        with pytest.raises(RusticError) as failed:
            Rustic().forget(repository, (SNAPSHOT_ID,))

        assert failed.value.code == "rustic_forget_unconfirmed"


class TestStorage:
    def test_separates_marked_data_from_what_is_stored(
        self, fake_rustic: FakeRustic, repository: Repository
    ) -> None:
        fake_rustic(_printing(_report()))

        storage = Rustic().storage(repository)

        assert (storage.stored_packs, storage.stored_bytes) == (4, 4_000)
        assert (storage.marked_packs, storage.marked_bytes) == (2, 500)

    @pytest.mark.parametrize(
        "changed",
        [
            pytest.param(_report([*FILES[:3], {**PACKS, "size": 4_001}]), id="packs"),
            pytest.param(
                _report([*FILES[:2], {**FILES[2], "size": 211}, PACKS]), id="index"
            ),
            pytest.param(
                _report(packs=[{"blob_type": "data", "count": 9}]), id="used-packs"
            ),
            pytest.param(
                _report(blobs=[{"blob_type": "data", "count": 9, "size": 3_380}]),
                id="used-blobs",
            ),
        ],
    )
    def test_distinguishes_another_state_of_the_repository(
        self,
        fake_rustic: FakeRustic,
        repository: Repository,
        changed: dict[str, object],
    ) -> None:
        fake_rustic(_printing(_report()))
        before = Rustic().storage(repository)
        fake_rustic(_printing(_report()))
        repeated = Rustic().storage(repository)
        fake_rustic(_printing(changed))

        assert repeated == before
        assert Rustic().storage(repository).fingerprint != before.fingerprint

    @pytest.mark.parametrize(
        "answer",
        [
            pytest.param("", id="empty"),
            pytest.param({"files": {"repo": FILES}}, id="no-index"),
            pytest.param(_report(FILES[:3]), id="no-packs"),
            pytest.param(_report([*FILES, PACKS]), id="packs-twice"),
            pytest.param(_report([*FILES[:3], {**PACKS, "size": -1}]), id="negative"),
            pytest.param(_report([*FILES[:3], {**PACKS, "count": "4"}]), id="text"),
            pytest.param(
                _report(packs_delete=[{"blob_type": "tree"}]), id="uncounted-marked"
            ),
        ],
    )
    def test_rejects_a_malformed_report(
        self, fake_rustic: FakeRustic, repository: Repository, answer: object
    ) -> None:
        fake_rustic(_printing(answer))

        with pytest.raises(RusticError) as failed:
            Rustic().storage(repository)

        assert failed.value.code == "rustic_output_invalid"
