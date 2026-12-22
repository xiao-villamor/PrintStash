"""Verification, upload and restore share structural rules for backup manifests.

Verification used to compare the version as text only, so an archive declaring
``"version": 3`` skipped the identity rules: an operator saw a valid backup that
restore then refused. Every case here goes through both readers.
"""

from __future__ import annotations

import hashlib
import io
import json
import sqlite3
import tarfile
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

import pytest

from app.modules.analytics.telemetry_archive import ARTIFACT
from app.modules.backups.backup.adoption import upload_backup_archive
from app.modules.backups.backup.archive_format import read_archive_manifest
from app.modules.backups.backup.contracts import BackupVerification
from app.modules.backups.backup.restore_staging import _stage_restore_archive
from app.modules.backups.backup.verification import verify_backup
from app.modules.storage.storage_backend.runtime import get_backend
from tests.integration._backup_harness import BackupEnv

INVALID = "backup_manifest_invalid"
MISSING = "backup_member_missing"
FOREIGN = "backup_storage_namespace_mismatch"
OUTSIDE = "backup_restore_key_outside_storage"
WRONG_SIZE = "backup_member_size_mismatch"
WRONG_HASH = "backup_member_hash_mismatch"
TELEMETRY = "backup_telemetry_invalid"
DATABASE = "db.sqlite3"
FIRST = "files/00000000-first.stl"
SECOND = "files/00000001-second.stl"
UPLOAD_NAME = "printstash-backup-20260101-000000-contract.tar.gz"


@dataclass
class ArchiveDraft:
    """An archive about to be written, open to one deviation from the format."""

    data_dir: Path
    manifest: dict
    members: list[tuple[tarfile.TarInfo, bytes]] = field(default_factory=list)

    @property
    def entries(self) -> list[dict]:
        return self.manifest["files"]

    def add(self, name: str, content: bytes = b"", *, kind: bytes = tarfile.REGTYPE):
        info = tarfile.TarInfo(name)
        info.type = kind
        info.size = len(content)
        self.members.append((info, content))

    def drop(self, name: str) -> None:
        self.members = [item for item in self.members if item[0].name != name]

    def write(self, path: Path) -> Path:
        body = json.dumps(self.manifest).encode()
        info = tarfile.TarInfo("manifest.json")
        info.size = len(body)
        with tarfile.open(path, "w:gz") as archive:
            archive.addfile(info, io.BytesIO(body))
            for member, content in self.members:
                archive.addfile(member, io.BytesIO(content))
        return path


Deviation = Callable[[ArchiveDraft], None]


def _database(tmp_path: Path) -> bytes:
    path = tmp_path / "snapshot.sqlite3"
    with sqlite3.connect(path) as connection:
        connection.execute("CREATE TABLE vault (id INTEGER PRIMARY KEY)")
    connection.close()
    return path.read_bytes()


@pytest.fixture
def draft(backup_env: BackupEnv, tmp_path: Path) -> ArchiveDraft:
    """A v3 archive with two blobs, in the shape every release since 0.13 writes."""
    backend = get_backend()
    result = ArchiveDraft(data_dir=backup_env.data_dir, manifest={})
    result.add("db.sqlite3", _database(tmp_path))
    entries = []
    for member, content in ((FIRST, b"first solid"), (SECOND, b"second solid")):
        key = str(backup_env.data_dir / member.rsplit("-", 1)[-1])
        entries.append(
            {
                "member": member,
                "arc": member,
                "key": key,
                "provider": "local",
                "provider_id": "local",
                "transport": "local",
                "namespace": backend.namespace_for(key),
                "size": len(content),
                "sha256": hashlib.sha256(content).hexdigest(),
            }
        )
        result.add(member, content)
    namespace = entries[0]["namespace"]
    result.manifest = {
        "version": "3",
        "created_at": "2026-01-01T00:00:00+00:00",
        "app_version": "0.17.1",
        "storage_backend": "local",
        "provider_id": "local",
        "transport": "local",
        "namespace": namespace,
        "namespaces": [namespace],
        "file_count": len(entries),
        "files": entries,
    }
    return result


def _unchanged(_draft: ArchiveDraft) -> None:
    pass


def _set(**changes: object) -> Deviation:
    return lambda draft: draft.manifest.update(changes)


def _unset(*names: str) -> Deviation:
    def apply(draft: ArchiveDraft) -> None:
        for name in names:
            del draft.manifest[name]

    return apply


def _set_entry(**changes: object) -> Deviation:
    return lambda draft: draft.entries[1].update(changes)


def _unset_entry(name: str) -> Deviation:
    return lambda draft: draft.entries[1].pop(name)


def _drop_member(name: str) -> Deviation:
    return lambda draft: draft.drop(name)


def _add_member(name: str, kind: bytes = tarfile.REGTYPE) -> Deviation:
    return lambda draft: draft.add(name, b"", kind=kind)


def _then(*steps: Deviation) -> Deviation:
    def apply(draft: ArchiveDraft) -> None:
        for step in steps:
            step(draft)

    return apply


def _without_files(draft: ArchiveDraft) -> None:
    for entry in draft.entries:
        draft.drop(entry["member"])
    draft.manifest.update(files=[], file_count=0, namespace=None, namespaces=[])


def _only(manifest: dict) -> Deviation:
    def apply(draft: ArchiveDraft) -> None:
        _without_files(draft)
        draft.manifest = manifest

    return apply


def _v2(draft: ArchiveDraft) -> None:
    _unset("provider_id", "transport", "namespace", "namespaces")(draft)
    draft.manifest["version"] = "2"
    for entry in draft.entries:
        del entry["provider_id"], entry["transport"]


def _v1(draft: ArchiveDraft) -> None:
    """The entry 0.11.1 through 0.12.1 wrote: archive name, key and size."""
    _v2(draft)
    draft.manifest["version"] = "1"
    draft.manifest["files"] = [
        {"arc": entry["arc"], "key": entry["key"], "size": entry["size"]}
        for entry in draft.entries
    ]


def _share_destination(draft: ArchiveDraft) -> None:
    draft.entries[1]["key"] = draft.entries[0]["key"]


def _uppercase_digest(draft: ArchiveDraft) -> None:
    draft.entries[1]["sha256"] = draft.entries[1]["sha256"].upper()


def _rename_outside_files(draft: ArchiveDraft) -> None:
    draft.entries[1]["arc"] = draft.members[2][0].name = "elsewhere/second.stl"


def _repeat_manifest(draft: ArchiveDraft) -> None:
    draft.add("manifest.json", json.dumps(draft.manifest).encode())


def _declare_ledger(draft: ArchiveDraft) -> None:
    draft.manifest["analytics_telemetry"] = {
        "size": 0,
        "rows": 0,
        "sha256": hashlib.sha256(b"").hexdigest(),
    }
    draft.add(ARTIFACT)


def _declare_database(**changes: object) -> Deviation:
    """The evidence every new archive carries, or a broken one."""

    def apply(draft: ArchiveDraft) -> None:
        content = next(body for info, body in draft.members if info.name == DATABASE)
        draft.manifest["database"] = {
            "size": len(content),
            "sha256": hashlib.sha256(content).hexdigest(),
        } | changes

    return apply


ROW = {
    "printer_id": 1,
    "sampled_at": "2026-01-02T03:04:05+00:00",
    "state": "printing",
    "print_job_id": 73,
    "nozzle_c": 210.5,
    "bed_c": 60.0,
    "chamber_c": None,
    "progress": 25.0,
    "fan": 0.0,
    "speed": 100.0,
}
LATER = ROW | {"sampled_at": "2026-01-02T03:04:10+00:00"}


def _carry_ledger(*rows: dict, count: int | None = None) -> Deviation:
    """A ledger whose length and digest are right, whatever its rows say."""

    def apply(draft: ArchiveDraft) -> None:
        content = b"".join(json.dumps(row).encode() + b"\n" for row in rows)
        draft.manifest["analytics_telemetry"] = {
            "size": len(content),
            "rows": len(rows) if count is None else count,
            "sha256": hashlib.sha256(content).hexdigest(),
        }
        draft.add(ARTIFACT, content)

    return apply


ACCEPTED = [
    pytest.param(_unchanged, id="v3"),
    pytest.param(_declare_database(), id="v3-database-evidence"),
    pytest.param(_carry_ledger(ROW, LATER), id="v3-telemetry-before-cadence"),
    pytest.param(_without_files, id="v3-empty-library"),
    pytest.param(_set(version=3), id="v3-numeric-version"),
    pytest.param(_declare_ledger, id="v3-telemetry-ledger"),
    pytest.param(_add_member("files", tarfile.DIRTYPE), id="v3-directory-member"),
    pytest.param(_v2, id="v2"),
    pytest.param(_then(_v2, _set(version=2)), id="v2-numeric-version"),
    pytest.param(_v1, id="v1"),
    pytest.param(_then(_v1, _set(version=1)), id="v1-numeric-version"),
    pytest.param(_then(_v1, _unset_entry("size")), id="v1-before-0.11.1-no-size"),
    pytest.param(_then(_v1, _unset("file_count")), id="v1-no-file-count"),
]

REFUSED = [
    pytest.param(
        _set(database="intact"),
        (INVALID, DATABASE),
        INVALID,
        id="database-evidence-not-an-object",
    ),
    pytest.param(
        _declare_database(size=True),
        (INVALID, DATABASE),
        INVALID,
        id="database-boolean-size",
    ),
    pytest.param(
        _declare_database(sha256="abc"),
        (INVALID, DATABASE),
        INVALID,
        id="database-short-digest",
    ),
    pytest.param(
        _declare_database(size=1),
        (WRONG_SIZE, DATABASE),
        WRONG_SIZE,
        id="database-size",
    ),
    pytest.param(
        _add_member(SECOND, tarfile.DIRTYPE),
        (MISSING, SECOND),
        INVALID,
        id="blob-shadowed-by-directory",
    ),
    pytest.param(
        _add_member("db.sqlite3", tarfile.DIRTYPE),
        (MISSING, "db.sqlite3"),
        INVALID,
        id="db-shadowed-by-directory",
    ),
    pytest.param(_set_entry(size=True), (INVALID, SECOND), FOREIGN, id="boolean-size"),
    pytest.param(
        _set(file_count=2.0), (INVALID, "file_count"), INVALID, id="float-count"
    ),
    pytest.param(
        _only({"version": 3, "files": [], "file_count": 0}),
        (INVALID, "manifest.json"),
        INVALID,
        id="v3-numeric-version-without-identity",
    ),
    pytest.param(
        _only({"version": "3", "files": [], "file_count": 0}),
        (INVALID, "manifest.json"),
        INVALID,
        id="v3-without-identity",
    ),
    pytest.param(
        _unset("transport"), (INVALID, "manifest.json"), INVALID, id="v3-no-transport"
    ),
    pytest.param(
        _then(_set(version=3), _unset("transport")),
        (INVALID, "manifest.json"),
        INVALID,
        id="v3-numeric-version-no-transport",
    ),
    pytest.param(
        _unset("provider_id"),
        (INVALID, "manifest.json"),
        INVALID,
        id="v3-no-provider-id",
    ),
    pytest.param(
        _set(namespaces=[42]),
        (INVALID, "manifest.json"),
        INVALID,
        id="v3-namespace-not-text",
    ),
    pytest.param(
        _set(namespaces=[]),
        (INVALID, "manifest.json"),
        FOREIGN,
        id="v3-namespaces-differ-from-entries",
    ),
    pytest.param(
        _set(namespace=None),
        (INVALID, "manifest.json"),
        FOREIGN,
        id="v3-single-namespace-not-named",
    ),
    pytest.param(
        _set(file_count=3), (INVALID, "file_count"), INVALID, id="v3-file-count"
    ),
    pytest.param(
        _then(_v2, _unset("file_count")),
        (INVALID, "file_count"),
        INVALID,
        id="v2-no-file-count",
    ),
    pytest.param(_share_destination, (INVALID, SECOND), INVALID, id="v3-shared-key"),
    pytest.param(
        _then(_v2, _share_destination), (INVALID, SECOND), INVALID, id="v2-shared-key"
    ),
    pytest.param(
        _then(_v1, _share_destination), (INVALID, SECOND), INVALID, id="v1-shared-key"
    ),
    pytest.param(
        _uppercase_digest, (INVALID, SECOND), FOREIGN, id="v3-uppercase-digest"
    ),
    pytest.param(
        _then(_v2, _uppercase_digest),
        (INVALID, SECOND),
        FOREIGN,
        id="v2-uppercase-digest",
    ),
    pytest.param(
        _set_entry(sha256="abc"), (INVALID, SECOND), FOREIGN, id="v3-short-digest"
    ),
    pytest.param(_unset_entry("sha256"), (INVALID, SECOND), FOREIGN, id="v3-no-digest"),
    pytest.param(
        _set_entry(size=-1), (INVALID, SECOND), FOREIGN, id="v3-negative-size"
    ),
    pytest.param(
        _set_entry(size="12"), (INVALID, SECOND), FOREIGN, id="v3-size-as-text"
    ),
    pytest.param(
        _unset_entry("provider"), (INVALID, SECOND), FOREIGN, id="v3-entry-no-provider"
    ),
    pytest.param(
        _set_entry(provider=None),
        (INVALID, SECOND),
        FOREIGN,
        id="v3-entry-null-provider",
    ),
    pytest.param(
        _unset_entry("provider_id"),
        (INVALID, SECOND),
        FOREIGN,
        id="v3-entry-no-provider-id",
    ),
    pytest.param(
        _unset_entry("transport"),
        (INVALID, SECOND),
        FOREIGN,
        id="v3-entry-no-transport",
    ),
    pytest.param(
        _set_entry(transport="s3"),
        (INVALID, SECOND),
        FOREIGN,
        id="v3-entry-transport-differs-from-archive",
    ),
    pytest.param(
        _set_entry(provider="s3"),
        (INVALID, SECOND),
        FOREIGN,
        id="v3-entries-name-two-providers",
    ),
    pytest.param(
        _then(_v2, _unset_entry("provider")),
        (INVALID, SECOND),
        FOREIGN,
        id="v2-entry-no-provider",
    ),
    pytest.param(
        _unset_entry("namespace"),
        (INVALID, SECOND),
        FOREIGN,
        id="v3-entry-no-namespace",
    ),
    pytest.param(_unset_entry("key"), (INVALID, SECOND), INVALID, id="v3-no-key"),
    pytest.param(
        _then(_v1, _unset_entry("key")), (INVALID, SECOND), INVALID, id="v1-no-key"
    ),
    pytest.param(
        _then(_v1, _rename_outside_files),
        (INVALID, "elsewhere/second.stl"),
        INVALID,
        id="v1-member-outside-files",
    ),
    pytest.param(
        _then(_v1, _unset("files")), (INVALID, "files"), INVALID, id="v1-no-files"
    ),
    pytest.param(
        _set(version="4"), (INVALID, "version"), INVALID, id="unsupported-version"
    ),
    pytest.param(_unset("version"), (INVALID, "version"), INVALID, id="no-version"),
    pytest.param(
        _repeat_manifest,
        (INVALID, "manifest.json"),
        INVALID,
        id="two-manifests",
    ),
    pytest.param(
        _drop_member("db.sqlite3"), (MISSING, "db.sqlite3"), INVALID, id="no-database"
    ),
    pytest.param(_drop_member(SECOND), (MISSING, SECOND), INVALID, id="v3-no-blob"),
    pytest.param(_add_member(SECOND), (MISSING, SECOND), INVALID, id="v3-two-blobs"),
    pytest.param(
        _add_member("files/extra.stl"), (INVALID, "files"), INVALID, id="v3-extra-blob"
    ),
    pytest.param(
        _add_member("notes.txt"), (INVALID, "notes.txt"), INVALID, id="v3-extra-member"
    ),
    pytest.param(
        _add_member("../escape"), (INVALID, "../escape"), INVALID, id="unsafe-member"
    ),
    pytest.param(
        _add_member("link", tarfile.SYMTYPE), (INVALID, "link"), INVALID, id="symlink"
    ),
]


def _verify(archive: Path) -> BackupVerification:
    return verify_backup("contract", archive_path=archive, record_audit=False)


class TestArchiveContract:
    @pytest.mark.parametrize("deviate", ACCEPTED)
    def test_verified_archive_is_readable_for_restore(
        self, draft: ArchiveDraft, tmp_path: Path, deviate: Deviation
    ) -> None:
        deviate(draft)
        archive = draft.write(tmp_path / "accepted.tar.gz")
        staging = tmp_path / "staging"
        staging.mkdir()

        result = _verify(archive)

        assert result.findings == []
        assert (result.valid, result.app_compatible) == (True, True)
        assert read_archive_manifest(archive) == draft.manifest
        _database_path, blobs, _ledger = _stage_restore_archive(archive, staging)
        assert [blob.key for blob in blobs] == [e["key"] for e in draft.entries]

    @pytest.mark.parametrize("deviate", ACCEPTED)
    def test_verified_archive_can_be_uploaded(
        self, draft: ArchiveDraft, tmp_path: Path, deviate: Deviation
    ) -> None:
        deviate(draft)
        archive = draft.write(tmp_path / "accepted.tar.gz")

        uploaded = upload_backup_archive(UPLOAD_NAME, io.BytesIO(archive.read_bytes()))

        assert Path(uploaded.path).read_bytes() == archive.read_bytes()

    @pytest.mark.parametrize(("deviate", "finding", "restore_code"), REFUSED)
    def test_archive_restore_would_refuse_fails_verification(
        self,
        draft: ArchiveDraft,
        tmp_path: Path,
        deviate: Deviation,
        finding: tuple[str, str],
        restore_code: str,
    ) -> None:
        deviate(draft)
        archive = draft.write(tmp_path / "refused.tar.gz")

        result = _verify(archive)

        assert result.valid is False
        assert finding in {(f["code"], f["member"]) for f in result.findings}
        with pytest.raises(RuntimeError, match=f"^{restore_code}$"):
            read_archive_manifest(archive)

    @pytest.mark.parametrize(("deviate", "_finding", "restore_code"), REFUSED)
    def test_refused_archive_never_reaches_a_restore_destination(
        self,
        draft: ArchiveDraft,
        tmp_path: Path,
        deviate: Deviation,
        _finding: tuple[str, str],
        restore_code: str,
    ) -> None:
        deviate(draft)
        archive = draft.write(tmp_path / "refused.tar.gz")
        staging = tmp_path / "staging"
        staging.mkdir()

        with pytest.raises(RuntimeError, match=f"^{restore_code}$"):
            _stage_restore_archive(archive, staging)

        assert list(staging.iterdir()) == []
        assert list(draft.data_dir.glob("*.stl")) == []


class TestDatabaseEvidence:
    def test_a_replaced_database_is_refused_everywhere(
        self, draft: ArchiveDraft, tmp_path: Path
    ) -> None:
        """Same length, still a sound SQLite file: only the digest tells."""
        _declare_database(sha256="0" * 64)(draft)
        archive = draft.write(tmp_path / "replaced.tar.gz")
        staging = tmp_path / "staging"
        staging.mkdir()

        assert _verify(archive).findings == [{"code": WRONG_HASH, "member": DATABASE}]
        with pytest.raises(RuntimeError, match=f"^{WRONG_HASH}$"):
            _stage_restore_archive(archive, staging)
        assert list(staging.glob("blob-*")) == []
        with pytest.raises(RuntimeError, match=f"^{WRONG_HASH}$"):
            upload_backup_archive(UPLOAD_NAME, io.BytesIO(archive.read_bytes()))


class TestTelemetryRows:
    @pytest.mark.parametrize(
        "deviate",
        [
            pytest.param(_carry_ledger(ROW, LATER | {"state": "?"}), id="last-row"),
            pytest.param(_carry_ledger(LATER, ROW), id="out-of-order"),
            pytest.param(_carry_ledger(ROW, count=2), id="missing-row"),
            pytest.param(
                _carry_ledger(ROW | {"sampled_at": "0001-01-01T00:00:00+14:00"}),
                id="before-the-first-instant",
            ),
            pytest.param(
                _carry_ledger(ROW | {"sampled_at": "9999-12-31T23:59:59-14:00"}),
                id="after-the-last-instant",
            ),
        ],
    )
    def test_rows_restore_could_not_install_fail_verification(
        self, draft: ArchiveDraft, tmp_path: Path, deviate: Deviation
    ) -> None:
        deviate(draft)
        archive = draft.write(tmp_path / "rows.tar.gz")
        staging = tmp_path / "staging"
        staging.mkdir()

        assert _verify(archive).findings == [{"code": TELEMETRY}]
        with pytest.raises(RuntimeError, match=f"^{TELEMETRY}$"):
            _stage_restore_archive(archive, staging)


class TestStorageCompatibility:
    """An intact archive from another store is valid, but not restorable here."""

    def test_foreign_store_is_a_restore_refusal_only(
        self, draft: ArchiveDraft, tmp_path: Path
    ) -> None:
        draft.manifest.update(provider_id="s3_aws", transport="s3")
        for entry in draft.entries:
            entry.update(provider="s3", provider_id="s3_aws", transport="s3")
        archive = draft.write(tmp_path / "foreign.tar.gz")

        assert _verify(archive).valid is True
        with pytest.raises(RuntimeError, match=f"^{FOREIGN}$"):
            read_archive_manifest(archive)

    def test_foreign_namespace_is_a_restore_refusal_only(
        self, draft: ArchiveDraft, tmp_path: Path
    ) -> None:
        draft.manifest.update(namespace="data:/other", namespaces=["data:/other"])
        for entry in draft.entries:
            entry["namespace"] = "data:/other"
        archive = draft.write(tmp_path / "namespace.tar.gz")

        assert _verify(archive).valid is True
        with pytest.raises(RuntimeError, match=f"^{FOREIGN}$"):
            read_archive_manifest(archive)

    def test_destination_outside_storage_is_a_restore_refusal_only(
        self, draft: ArchiveDraft, tmp_path: Path
    ) -> None:
        draft.entries[1]["key"] = str(tmp_path / "outside.stl")
        archive = draft.write(tmp_path / "outside.tar.gz")

        assert _verify(archive).valid is True
        with pytest.raises(RuntimeError, match=f"^{OUTSIDE}$"):
            read_archive_manifest(archive)

    @pytest.mark.parametrize("deviate", [_unchanged, _v2, _v1], ids=["v3", "v2", "v1"])
    def test_upload_refuses_an_archive_restore_could_not_place(
        self,
        draft: ArchiveDraft,
        tmp_path: Path,
        deviate: Deviation,
    ) -> None:
        draft.entries[1]["key"] = str(tmp_path / "outside.stl")
        deviate(draft)
        archive = draft.write(tmp_path / "outside.tar.gz")

        with pytest.raises(RuntimeError, match=f"^{OUTSIDE}$"):
            upload_backup_archive(UPLOAD_NAME, io.BytesIO(archive.read_bytes()))


class TestHistoricalLoss:
    def test_v1_archive_missing_a_blob_stays_restorable(
        self, draft: ArchiveDraft, tmp_path: Path
    ) -> None:
        """Releases before 0.11.1 skipped a blob that vanished mid-backup."""
        _v1(draft)
        draft.drop(SECOND)
        archive = draft.write(tmp_path / "partial.tar.gz")

        assert (MISSING, SECOND) in {
            (f["code"], f["member"]) for f in _verify(archive).findings
        }
        assert read_archive_manifest(archive) == draft.manifest

    def test_v1_upload_accounts_for_every_member_it_brings(
        self, draft: ArchiveDraft, tmp_path: Path
    ) -> None:
        """Restore still reads such a v1 archive when this vault already owns it."""
        _v1(draft)
        draft.add("files/undeclared.stl", b"unlisted")
        archive = draft.write(tmp_path / "undeclared.tar.gz")

        assert read_archive_manifest(archive) == draft.manifest
        with pytest.raises(RuntimeError, match=f"^{INVALID}$"):
            upload_backup_archive(UPLOAD_NAME, io.BytesIO(archive.read_bytes()))
