"""The pinned Rustic release keeps every promise a recovery depends on.

These run the real executable from PATH against real repositories, because its exit
codes, JSON and wording are the contract the adapter decodes.
"""

from __future__ import annotations

import os
import shutil
import tarfile
import uuid
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

import boto3
import pytest
from botocore.config import Config

from app.modules.backups.rustic.cli import Repository, Rustic, RusticError
from tests.containers import S3_ACCESS_KEY, S3_SECRET_KEY, s3_endpoint

PASSWORD = 'not a "real" $passw\\ord ñ'
ARCHIVE_LIMIT = 100 * 1024 * 1024
PAYLOAD = os.urandom(3 * 1024 * 1024)


@pytest.fixture
def repository(tmp_path: Path) -> Repository:
    return Repository(str(tmp_path / "repository"), PASSWORD, {})


@pytest.fixture
def replica(tmp_path: Path) -> Repository:
    return Repository(str(tmp_path / "replica"), "another-fake-password", {})


@dataclass(frozen=True)
class Saved:
    """A repository that already holds one snapshot of the source."""

    repository: Repository
    snapshot: str


@pytest.fixture(scope="module")
def rustic() -> Rustic:
    return Rustic()


def _write_source(folder: Path) -> Path:
    (folder / "files" / "ab").mkdir(parents=True)
    (folder / "manifest.json").write_text('{"point": 1}')
    (folder / "files" / "ab" / "pieza ñ.stl").write_bytes(PAYLOAD)
    return folder


@pytest.fixture
def source(tmp_path: Path) -> Path:
    return _write_source(tmp_path / "source with spaces")


@pytest.fixture(scope="module")
def prepared(rustic: Rustic, tmp_path_factory: pytest.TempPathFactory) -> Saved:
    folder = tmp_path_factory.mktemp("prepared")
    repository = Repository(str(folder / "repository"), PASSWORD, {})
    rustic.init(repository)
    content = _write_source(folder / "source")
    return Saved(repository, rustic.backup(repository, content, ("run:1", "backup:a")))


@pytest.fixture
def saved(prepared: Saved, repository: Repository) -> Saved:
    shutil.copytree(prepared.repository.location, repository.location)
    return Saved(repository, prepared.snapshot)


@pytest.fixture
def bucket() -> Iterator[str]:
    name = f"printstash-rustic-{uuid.uuid4().hex[:12]}"
    client = boto3.client(
        "s3",
        endpoint_url=s3_endpoint(),
        aws_access_key_id=S3_ACCESS_KEY,
        aws_secret_access_key=S3_SECRET_KEY,
        region_name="us-east-1",
        config=Config(s3={"addressing_style": "path"}),
    )
    client.create_bucket(Bucket=name)
    yield name
    pages = client.get_paginator("list_objects_v2").paginate(Bucket=name)
    for item in pages.search("Contents[]"):
        if item is not None:
            client.delete_object(Bucket=name, Key=item["Key"])
    client.delete_bucket(Bucket=name)


@pytest.fixture
def s3_repository(bucket: str) -> Repository:
    return Repository(
        "opendal:s3",
        PASSWORD,
        {
            "bucket": bucket,
            "root": "snapshots/main",
            "access_key_id": S3_ACCESS_KEY,
            "secret_access_key": S3_SECRET_KEY,
            "endpoint": s3_endpoint(),
            "region": "us-east-1",
            "enable_virtual_host_style": "false",
            "disable_config_load": "true",
            "disable_ec2_metadata": "true",
        },
    )


def _members(archive: Path) -> dict[str, bytes]:
    with tarfile.open(archive) as stream:
        return {
            member.name: content.read()
            for member in stream
            if (content := stream.extractfile(member)) is not None
        }


def _damage_largest_pack(repository: Repository) -> None:
    packs = [p for p in Path(repository.location, "data").rglob("*") if p.is_file()]
    pack = max(packs, key=lambda path: path.stat().st_size)
    pack.chmod(0o600)
    with pack.open("r+b") as stream:
        stream.seek(1000)
        stream.write(b"damaged" * 10)


class TestInit:
    def test_returns_the_identity_that_reopens_it(
        self, rustic: Rustic, repository: Repository
    ) -> None:
        created = rustic.init(repository)

        assert len(created) == 64
        assert rustic.identity(repository) == created

    def test_refuses_an_existing_repository(self, rustic: Rustic, saved: Saved) -> None:
        with pytest.raises(RusticError) as failed:
            rustic.init(saved.repository)

        assert failed.value.code == "rustic_repository_exists"
        assert [item.id for item in rustic.snapshots(saved.repository)] == [
            saved.snapshot
        ]

    def test_refuses_a_folder_with_other_files(
        self, rustic: Rustic, repository: Repository
    ) -> None:
        folder = Path(repository.location)
        folder.mkdir()
        (folder / "holiday.jpg").write_bytes(b"photo")

        with pytest.raises(RusticError) as failed:
            rustic.init(repository)

        assert failed.value.code == "rustic_repository_not_empty"
        assert [path.name for path in folder.iterdir()] == ["holiday.jpg"]

    def test_refuses_a_location_whose_mount_is_gone(
        self, rustic: Rustic, tmp_path: Path
    ) -> None:
        repository = Repository(str(tmp_path / "mount" / "main"), PASSWORD, {})

        with pytest.raises(RusticError) as failed:
            rustic.init(repository)

        assert failed.value.code == "rustic_location_unavailable"
        assert not (tmp_path / "mount").exists()

    @pytest.mark.s3
    def test_refuses_an_existing_s3_repository(
        self, rustic: Rustic, s3_repository: Repository
    ) -> None:
        created = rustic.init(s3_repository)

        with pytest.raises(RusticError) as failed:
            rustic.init(s3_repository)

        assert failed.value.code == "rustic_repository_exists"
        assert rustic.identity(s3_repository) == created


class TestIdentity:
    def test_reports_a_rejected_password(self, rustic: Rustic, saved: Saved) -> None:
        with pytest.raises(RusticError) as failed:
            rustic.identity(Repository(saved.repository.location, "wrong", {}))

        assert failed.value.code == "rustic_password_rejected"

    def test_reports_a_missing_repository_without_creating_it(
        self, rustic: Rustic, repository: Repository
    ) -> None:
        with pytest.raises(RusticError) as failed:
            rustic.identity(repository)

        assert failed.value.code == "rustic_repository_missing"
        assert not Path(repository.location).exists()

    def test_ignores_ambient_profiles(
        self,
        rustic: Rustic,
        saved: Saved,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        hostile = f'[global.hooks]\nrun-before = ["touch {tmp_path}/hooked"]\n'
        profiles = tmp_path / "home" / ".config" / "rustic"
        profiles.mkdir(parents=True)
        (profiles / "rustic.toml").write_text(hostile)
        (tmp_path / "rustic.toml").write_text(hostile)
        monkeypatch.setenv("HOME", str(tmp_path / "home"))
        monkeypatch.setenv("RUSTIC_REPOSITORY", str(tmp_path / "elsewhere"))

        assert len(rustic.identity(saved.repository)) == 64
        assert not (tmp_path / "hooked").exists()

    @pytest.mark.s3
    def test_distinguishes_rejected_s3_credentials_from_an_absent_repository(
        self, rustic: Rustic, s3_repository: Repository
    ) -> None:
        intruder = Repository(
            s3_repository.location,
            PASSWORD,
            {**s3_repository.options, "secret_access_key": "wrong"},
        )

        with pytest.raises(RusticError) as failed:
            rustic.identity(intruder)

        assert failed.value.code == "rustic_repository_unavailable"

    @pytest.mark.s3
    def test_reports_an_absent_s3_repository(
        self, rustic: Rustic, s3_repository: Repository
    ) -> None:
        with pytest.raises(RusticError) as failed:
            rustic.identity(s3_repository)

        assert failed.value.code == "rustic_repository_missing"


class TestBackup:
    def test_reuses_unchanged_content(
        self, rustic: Rustic, saved: Saved, source: Path
    ) -> None:
        (source / "manifest.json").write_text('{"point": 2}')

        second = rustic.backup(saved.repository, source, ("run:2",))

        listed = rustic.snapshots(saved.repository)
        added = {item.id: item.added_bytes for item in listed}
        assert added[saved.snapshot] > len(PAYLOAD)
        assert added[second] < 100_000

    def test_reports_an_incomplete_backup(
        self, rustic: Rustic, saved: Saved, source: Path
    ) -> None:
        (source / "files" / "unreadable").touch(mode=0)

        with pytest.raises(RusticError) as failed:
            rustic.backup(saved.repository, source, ("run:2",))

        listed = rustic.snapshots(saved.repository)
        assert failed.value.code == "rustic_backup_incomplete"
        assert sorted(item.error_count for item in listed) == [0, 1]


class TestSnapshots:
    def test_lists_every_snapshot_of_an_unchanged_tree(
        self, rustic: Rustic, saved: Saved, source: Path
    ) -> None:
        second = rustic.backup(saved.repository, source, ("run:2",))

        listed = rustic.snapshots(saved.repository)

        assert {item.id: (item.tags, item.original) for item in listed} == {
            saved.snapshot: (("backup:a", "run:1"), saved.snapshot),
            second: (("run:2",), second),
        }
        assert {item.size_bytes for item in listed} == {len(PAYLOAD) + 12}


class TestManifest:
    def test_reads_the_selected_snapshot(
        self, rustic: Rustic, saved: Saved, source: Path
    ) -> None:
        (source / "manifest.json").write_text('{"point": 2}')
        rustic.backup(saved.repository, source, ("run:2",))

        manifest = rustic.manifest(saved.repository, saved.snapshot)

        assert manifest == b'{"point": 1}'


class TestExport:
    def test_returns_the_files_that_were_backed_up(
        self, rustic: Rustic, saved: Saved, tmp_path: Path
    ) -> None:
        archive = tmp_path / "export.tar.gz"

        rustic.export(saved.repository, saved.snapshot, archive, ARCHIVE_LIMIT)

        assert _members(archive) == {
            "manifest.json": b'{"point": 1}',
            "files/ab/pieza ñ.stl": PAYLOAD,
        }
        assert archive.stat().st_mode & 0o777 == 0o600

    def test_keeps_an_existing_file(
        self, rustic: Rustic, repository: Repository, tmp_path: Path
    ) -> None:
        archive = tmp_path / "export.tar.gz"
        archive.write_bytes(b"pinned by a journal")

        with pytest.raises(RusticError) as failed:
            rustic.export(repository, "a" * 64, archive, ARCHIVE_LIMIT)

        assert failed.value.code == "rustic_export_exists"
        assert archive.read_bytes() == b"pinned by a journal"

    def test_removes_an_archive_with_damaged_content(
        self, rustic: Rustic, saved: Saved, tmp_path: Path
    ) -> None:
        _damage_largest_pack(saved.repository)
        archive = tmp_path / "export.tar.gz"

        with pytest.raises(RusticError) as failed:
            rustic.export(saved.repository, saved.snapshot, archive, ARCHIVE_LIMIT)

        assert failed.value.code == "rustic_export_failed"
        assert not archive.exists()

    @pytest.mark.s3
    def test_recovers_from_s3(
        self, rustic: Rustic, s3_repository: Repository, source: Path, tmp_path: Path
    ) -> None:
        rustic.init(s3_repository)
        snapshot = rustic.backup(s3_repository, source, ("run:1",))
        archive = tmp_path / "export.tar.gz"

        rustic.export(s3_repository, snapshot, archive, ARCHIVE_LIMIT)

        assert _members(archive)["files/ab/pieza ñ.stl"] == PAYLOAD


class TestCheck:
    def test_reads_the_whole_repository(self, saved: Saved) -> None:
        reported: list[tuple[int, int]] = []
        rustic = Rustic(progress=lambda done, total: reported.append((done, total)))

        rustic.check(saved.repository)

        assert reported[-1][0] == reported[-1][1] > len(PAYLOAD)

    def test_reports_a_damaged_pack(self, rustic: Rustic, saved: Saved) -> None:
        _damage_largest_pack(saved.repository)

        with pytest.raises(RusticError) as failed:
            rustic.check(saved.repository, saved.snapshot)

        assert failed.value.code == "rustic_repository_damaged"

    def test_ignores_damage_outside_the_selected_snapshot(
        self, rustic: Rustic, saved: Saved, tmp_path: Path
    ) -> None:
        small = tmp_path / "small"
        small.mkdir()
        (small / "manifest.json").write_text("{}")
        intact = rustic.backup(saved.repository, small, ("run:2",))
        _damage_largest_pack(saved.repository)

        assert rustic.check(saved.repository, intact) is None

    def test_finds_damage_that_no_snapshot_uses(
        self, rustic: Rustic, saved: Saved
    ) -> None:
        rustic.forget(saved.repository, (saved.snapshot,))
        _damage_largest_pack(saved.repository)

        with pytest.raises(RusticError) as failed:
            rustic.check(saved.repository)

        assert failed.value.code == "rustic_repository_damaged"


class TestCopy:
    def test_publishes_the_original_snapshot_in_a_new_repository(
        self, rustic: Rustic, saved: Saved, replica: Repository
    ) -> None:
        rustic.copy(saved.repository, replica, saved.snapshot, initialize=True)

        (copied,) = rustic.snapshots(replica)
        assert copied.original == saved.snapshot
        assert rustic.manifest(replica, copied.id) == b'{"point": 1}'

    def test_repeats_without_a_duplicate(
        self, rustic: Rustic, saved: Saved, replica: Repository
    ) -> None:
        rustic.copy(saved.repository, replica, saved.snapshot, initialize=True)

        rustic.copy(saved.repository, replica, saved.snapshot)

        assert [item.original for item in rustic.snapshots(replica)] == [saved.snapshot]

    def test_refuses_to_initialize_over_a_repository(
        self, rustic: Rustic, saved: Saved, replica: Repository
    ) -> None:
        rustic.init(replica)

        with pytest.raises(RusticError) as failed:
            rustic.copy(saved.repository, replica, saved.snapshot, initialize=True)

        assert failed.value.code == "rustic_repository_exists"
        assert rustic.snapshots(replica) == []

    def test_refuses_an_independently_created_repository(
        self, rustic: Rustic, saved: Saved, replica: Repository
    ) -> None:
        rustic.init(replica)

        with pytest.raises(RusticError) as failed:
            rustic.copy(saved.repository, replica, saved.snapshot)

        assert failed.value.code == "rustic_repository_incompatible"

    def test_refuses_its_own_repository(self, rustic: Rustic, saved: Saved) -> None:
        with pytest.raises(RusticError) as failed:
            rustic.copy(saved.repository, saved.repository, saved.snapshot)

        assert failed.value.code == "rustic_copy_same_repository"

    def test_reports_an_absent_snapshot(
        self, rustic: Rustic, saved: Saved, replica: Repository
    ) -> None:
        with pytest.raises(RusticError) as failed:
            rustic.copy(saved.repository, replica, "a" * 64, initialize=True)

        assert failed.value.code == "rustic_snapshot_unavailable"
        assert not Path(replica.location).exists()

    @pytest.mark.s3
    def test_replicates_a_local_snapshot_to_s3(
        self, rustic: Rustic, saved: Saved, s3_repository: Repository
    ) -> None:
        rustic.copy(saved.repository, s3_repository, saved.snapshot, initialize=True)

        (copied,) = rustic.snapshots(s3_repository)
        assert copied.original == saved.snapshot
        rustic.check(s3_repository, copied.id)

    @pytest.mark.s3
    def test_refuses_to_initialize_over_an_s3_repository(
        self, rustic: Rustic, saved: Saved, s3_repository: Repository
    ) -> None:
        rustic.init(s3_repository)

        with pytest.raises(RusticError) as failed:
            rustic.copy(
                saved.repository, s3_repository, saved.snapshot, initialize=True
            )

        assert failed.value.code == "rustic_repository_exists"


class TestForget:
    def test_removes_only_the_named_snapshots(
        self, rustic: Rustic, saved: Saved, source: Path
    ) -> None:
        second = rustic.backup(saved.repository, source, ("run:2",))

        rustic.forget(saved.repository, (saved.snapshot,))

        assert [item.id for item in rustic.snapshots(saved.repository)] == [second]

    def test_accepts_an_already_removed_snapshot(
        self, rustic: Rustic, saved: Saved
    ) -> None:
        rustic.forget(saved.repository, ("a" * 64,))

        assert [item.id for item in rustic.snapshots(saved.repository)] == [
            saved.snapshot
        ]


@pytest.fixture
def unused(rustic: Rustic, saved: Saved, source: Path) -> Repository:
    """A repository whose first snapshot was removed, leaving data that none uses."""
    (source / "manifest.json").write_text('{"point": 2}')
    rustic.backup(saved.repository, source, ("run:2",))
    rustic.forget(saved.repository, (saved.snapshot,))
    return saved.repository


def _repository_file_contents(repository: Repository) -> dict[str, tuple[bytes, int]]:
    root = Path(repository.location)
    return {
        str(path.relative_to(root)): (path.read_bytes(), path.stat().st_mtime_ns)
        for path in root.rglob("*")
        if path.is_file()
    }


class TestRehearsePrune:
    def test_leaves_every_file_as_it_was(
        self, rustic: Rustic, unused: Repository
    ) -> None:
        before = _repository_file_contents(unused)

        rustic.rehearse_prune(unused)

        assert _repository_file_contents(unused) == before

    def test_reports_a_prune_that_cannot_succeed(
        self, rustic: Rustic, unused: Repository
    ) -> None:
        for path in Path(unused.location, "data").rglob("*"):
            if path.is_file():
                path.unlink()

        with pytest.raises(RusticError) as failed:
            rustic.rehearse_prune(unused)

        assert failed.value.code == "rustic_prune_preview_failed"


class TestStorage:
    def test_describes_a_repository_without_snapshots(
        self, rustic: Rustic, repository: Repository
    ) -> None:
        rustic.init(repository)

        storage = rustic.storage(repository)

        assert (storage.stored_packs, storage.stored_bytes) == (0, 0)
        assert (storage.marked_packs, storage.marked_bytes) == (0, 0)

    def test_counts_what_a_prune_marks(
        self, rustic: Rustic, unused: Repository
    ) -> None:
        before = rustic.storage(unused)

        rustic.prune(unused)

        after = rustic.storage(unused)
        assert before.marked_packs == before.marked_bytes == 0
        assert after.marked_packs > 0
        assert 0 < after.marked_bytes < after.stored_bytes
        assert after.stored_packs >= before.stored_packs
        assert after.fingerprint != before.fingerprint

    @pytest.mark.s3
    def test_describes_an_s3_repository(
        self, rustic: Rustic, s3_repository: Repository, source: Path
    ) -> None:
        rustic.init(s3_repository)
        rustic.backup(s3_repository, source, ("run:1",))

        rustic.rehearse_prune(s3_repository)

        assert rustic.storage(s3_repository).stored_bytes > len(PAYLOAD)


class TestPrune:
    def test_keeps_the_content_of_retained_snapshots(
        self, rustic: Rustic, saved: Saved, source: Path, tmp_path: Path
    ) -> None:
        (source / "manifest.json").write_text('{"point": 2}')
        second = rustic.backup(saved.repository, source, ("run:2",))
        rustic.forget(saved.repository, (saved.snapshot,))

        rustic.prune(saved.repository)

        archive = tmp_path / "export.tar.gz"
        rustic.export(saved.repository, second, archive, ARCHIVE_LIMIT)
        assert _members(archive) == {
            "manifest.json": b'{"point": 2}',
            "files/ab/pieza ñ.stl": PAYLOAD,
        }
