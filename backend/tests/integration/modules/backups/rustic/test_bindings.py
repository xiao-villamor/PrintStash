"""A repository row reaches exactly one dedicated destination, or nothing.

Snapshots are written, copied and pruned at whatever place a row resolves to. A
wrong answer writes into the Vault, into another repository, or into an empty folder
left behind by an unmounted disk, so each doubtful place has to be refused.
"""

from __future__ import annotations

import json
import os
from collections.abc import Iterator
from pathlib import Path

import pytest
from sqlmodel import Session, select

from app.core.config import _overlay, settings
from app.db.models import LibrarySourceKind, StorageConnectionPurpose
from app.db.models.rustic import (
    RepositoryState,
    RusticRepository,
    RusticTask,
    SnapshotAction,
    SnapshotState,
)
from app.modules.backups.rustic import bindings, tasks
from app.modules.backups.rustic.cli import Repository, RusticError
from app.modules.storage.s3_prefixes import validate_migration_destination
from app.modules.storage.storage_backend.runtime import bind_backend, get_bound_backend
from app.modules.storage.storage_backend.s3 import S3StorageBackend
from app.modules.storage.storage_providers import TransportSpec
from tests.factories.credentials import build_rustic_repository
from tests.factories.ops import build_external_library, build_storage_connection
from tests.integration._backup_harness import BackupEnv

S3 = {
    "provider": "s3_self_hosted",
    "bucket": "backups",
    "root": "studio",
    "region": "us-east-1",
    "endpoint_url": "https://s3.example.test",
}
KEYS = {"access_key": "test-access", "secret_key": "test-secret"}
MANAGED = (
    "data_dir",
    "thumb_dir",
    "staging_dir",
    "backup_dir",
    "artifact_cache_root",
    "embedding_cache_dir",
    "failure_model_dir",
)


@pytest.fixture
def root(tmp_path: Path) -> Path:
    """A mounted disk selected as the repository root."""
    mounted = tmp_path / "disk"
    mounted.mkdir()
    _overlay["rustic_root"] = mounted
    return mounted


@pytest.fixture
def s3_vault() -> Iterator[None]:
    """The live Vault stored under ``vault`` in the backup bucket."""
    previous = get_bound_backend()
    options = {**S3, **KEYS, "root": "vault"}
    provider = options.pop("provider")
    bind_backend(
        S3StorageBackend(
            check_bucket=False,
            transport=TransportSpec(
                kind="s3", provider=provider, namespace="s3/vault", options=options
            ),
        )
    )
    yield
    bind_backend(previous)


def _row(**overrides: object) -> RusticRepository:
    values = {
        "name": "Offsite",
        "location": "offsite",
        "target": "",
        "password_secret": "repository-password",
    } | overrides
    return RusticRepository(**values)


def _connection(session: Session, configuration: dict | None = None, **overrides):
    return build_storage_connection(
        session,
        config_json=json.dumps(S3 | (configuration or {})),
        secret_json=json.dumps(KEYS),
        **overrides,
    )


class TestResolve:
    def test_resolves_a_local_folder_beneath_the_configured_root(
        self, db_session: Session, root: Path
    ) -> None:
        repository = bindings.resolve(db_session, _row())

        assert repository == Repository(
            str(root / "offsite"), "repository-password", {}
        )

    def test_resolves_a_saved_s3_connection_to_a_nested_prefix(
        self, db_session: Session
    ) -> None:
        connection = _connection(db_session)

        repository = bindings.resolve(db_session, _row(connection_id=connection.id))

        assert repository.location == "opendal:s3"
        assert repository.options == {
            "bucket": "backups",
            "root": "studio/offsite",
            "region": "us-east-1",
            "endpoint": "https://s3.example.test",
            "access_key_id": "test-access",
            "secret_access_key": "test-secret",
            "enable_virtual_host_style": "false",
            "disable_config_load": "true",
            "disable_ec2_metadata": "true",
        }

    def test_keeps_the_target_after_a_credential_rotation(
        self, db_session: Session
    ) -> None:
        connection = _connection(db_session)
        row = _row(connection_id=connection.id)
        row.target = bindings.target(bindings.resolve(db_session, row))
        connection.secret_json = json.dumps(KEYS | {"secret_key": "rotated-secret"})
        db_session.commit()

        repository = bindings.resolve(db_session, row)

        assert repository.options["secret_access_key"] == "rotated-secret"

    def test_keeps_the_target_through_a_root_alias(
        self, db_session: Session, root: Path, tmp_path: Path
    ) -> None:
        row = _row()
        row.target = bindings.target(bindings.resolve(db_session, row))
        alias = tmp_path / "alias"
        alias.symlink_to(root, target_is_directory=True)
        _overlay["rustic_root"] = alias

        repository = bindings.resolve(db_session, row)

        assert repository.location == str(root / "offsite")

    def test_resolves_an_enrolled_repository_that_is_present(
        self, db_session: Session, root: Path
    ) -> None:
        (root / "offsite").mkdir()
        (root / "offsite" / "config").write_bytes(b"sealed")

        repository = bindings.resolve(db_session, _row(rustic_id="a" * 64))

        assert repository.location == str(root / "offsite")

    @pytest.mark.parametrize(
        "locked",
        [
            pytest.param({"state": RepositoryState.LOCKED}, id="locked-state"),
            pytest.param({"password_secret": None}, id="lost-password"),
        ],
    )
    def test_refuses_a_locked_repository(
        self, db_session: Session, root: Path, locked: dict
    ) -> None:
        with pytest.raises(RusticError, match="^rustic_repository_locked$"):
            bindings.resolve(db_session, _row(**locked))

    @pytest.mark.parametrize(
        "location",
        [
            pytest.param("", id="empty"),
            pytest.param("..", id="parent"),
            pytest.param("a/b", id="nested"),
            pytest.param("/offsite", id="absolute"),
            pytest.param("offsite\n", id="newline"),
            pytest.param("-offsite", id="option-like"),
            pytest.param("a" * 65, id="too-long"),
        ],
    )
    def test_refuses_a_location_outside_one_folder_name(
        self, db_session: Session, root: Path, location: str
    ) -> None:
        with pytest.raises(RusticError, match="^rustic_location_invalid$"):
            bindings.resolve(db_session, _row(location=location))

    def test_accepts_the_longest_folder_name(
        self, db_session: Session, root: Path
    ) -> None:
        repository = bindings.resolve(db_session, _row(location="a" * 64))

        assert repository.location == str(root / ("a" * 64))

    def test_refuses_a_symlinked_repository_folder(
        self, db_session: Session, root: Path, tmp_path: Path
    ) -> None:
        (tmp_path / "elsewhere").mkdir()
        (root / "offsite").symlink_to(tmp_path / "elsewhere")

        with pytest.raises(RusticError, match="^rustic_location_invalid$"):
            bindings.resolve(db_session, _row())

    @pytest.mark.parametrize("role", MANAGED)
    def test_refuses_a_root_inside_managed_storage(
        self, db_session: Session, role: str
    ) -> None:
        _overlay["rustic_root"] = Path(getattr(settings, role)) / "repositories"

        with pytest.raises(RusticError, match="^rustic_root_overlap$"):
            bindings.resolve(db_session, _row())

    @pytest.mark.parametrize("setting", ["db_url", "secrets_key_file"])
    def test_refuses_a_root_holding_an_application_file(
        self, db_session: Session, root: Path, setting: str
    ) -> None:
        file = root / "application-file"
        _overlay[setting] = f"sqlite:///{file}" if setting == "db_url" else file

        with pytest.raises(RusticError, match="^rustic_root_overlap$"):
            bindings.resolve(db_session, _row())

    def test_refuses_a_folder_that_holds_a_mounted_library(
        self, db_session: Session, root: Path
    ) -> None:
        build_external_library(db_session, root / "offsite" / "models")

        with pytest.raises(RusticError, match="^rustic_location_overlap$"):
            bindings.resolve(db_session, _row())

    @pytest.mark.parametrize(
        ("overrides", "code"),
        [
            pytest.param({"enabled": False}, "disabled", id="disabled"),
            pytest.param(
                {"purpose": StorageConnectionPurpose.LIBRARY},
                "not_backup",
                id="library-only",
            ),
            pytest.param(
                {"kind": LibrarySourceKind.WEBDAV}, "unsupported", id="webdav"
            ),
        ],
    )
    def test_refuses_an_unusable_connection(
        self, db_session: Session, overrides: dict, code: str
    ) -> None:
        connection = _connection(db_session, **overrides)

        with pytest.raises(RusticError, match=f"^rustic_connection_{code}$"):
            bindings.resolve(db_session, _row(connection_id=connection.id))

    def test_refuses_a_connection_without_credentials(
        self, db_session: Session
    ) -> None:
        connection = _connection(db_session)
        connection.secret_json = "{}"
        db_session.commit()

        with pytest.raises(RusticError, match="^rustic_connection_invalid$"):
            bindings.resolve(db_session, _row(connection_id=connection.id))

    def test_refuses_a_connection_sealed_with_another_key(
        self, db_session: Session
    ) -> None:
        connection_id = _connection(db_session).id
        db_session.expunge_all()
        _overlay["secrets_key"] = "another-installation-key"

        with pytest.raises(RusticError, match="^rustic_connection_invalid$"):
            bindings.resolve(db_session, _row(connection_id=connection_id))

    def test_refuses_a_deleted_connection(self, db_session: Session) -> None:
        with pytest.raises(RusticError, match="^rustic_connection_missing$"):
            bindings.resolve(db_session, _row(connection_id=404))

    def test_refuses_the_prefix_that_holds_archives(self, db_session: Session) -> None:
        connection = _connection(db_session)
        row = _row(connection_id=connection.id, location="printstash-backups")

        with pytest.raises(RusticError, match="^rustic_location_overlap$"):
            bindings.resolve(db_session, row)

    def test_refuses_a_prefix_inside_another_repository(
        self, db_session: Session
    ) -> None:
        outer = _connection(db_session)
        build_rustic_repository(db_session, connection_id=outer.id, location="first")
        inner = _connection(db_session, {"root": "studio/first/nested"})

        with pytest.raises(RusticError, match="^rustic_location_overlap$"):
            bindings.resolve(db_session, _row(connection_id=inner.id))

    def test_allows_a_sibling_of_another_repository(self, db_session: Session) -> None:
        connection = _connection(db_session)
        build_rustic_repository(
            db_session, connection_id=connection.id, location="offsite2"
        )

        repository = bindings.resolve(db_session, _row(connection_id=connection.id))

        assert repository.options["root"] == "studio/offsite"

    def test_refuses_a_prefix_inside_the_live_vault(
        self, db_session: Session, s3_vault: None
    ) -> None:
        connection = _connection(db_session, {"root": "vault"})

        with pytest.raises(RusticError, match="^rustic_location_overlap$"):
            bindings.resolve(db_session, _row(connection_id=connection.id))

    def test_refuses_the_configured_archive_bucket_prefix(
        self, db_session: Session
    ) -> None:
        _overlay["backup_s3_bucket"] = S3["bucket"]
        _overlay["backup_s3_endpoint_url"] = S3["endpoint_url"]
        connection = _connection(db_session, {"root": "printstash-backups"})

        with pytest.raises(RusticError, match="^rustic_location_overlap$"):
            bindings.resolve(db_session, _row(connection_id=connection.id))

    def test_refuses_a_moved_local_root(
        self, db_session: Session, root: Path, tmp_path: Path
    ) -> None:
        row = _row()
        row.target = bindings.target(bindings.resolve(db_session, row))
        _overlay["rustic_root"] = tmp_path / "other"

        with pytest.raises(RusticError, match="^rustic_target_changed$"):
            bindings.resolve(db_session, row)

    @pytest.mark.parametrize(
        "change",
        [
            pytest.param({"bucket": "swapped"}, id="bucket"),
            pytest.param({"root": "swapped"}, id="prefix"),
            pytest.param({"endpoint_url": "https://other.example.test"}, id="endpoint"),
        ],
    )
    def test_refuses_a_redirected_connection(
        self, db_session: Session, change: dict
    ) -> None:
        connection = _connection(db_session)
        row = _row(connection_id=connection.id)
        row.target = bindings.target(bindings.resolve(db_session, row))
        connection.config_json = json.dumps(S3 | change)
        db_session.commit()

        with pytest.raises(RusticError, match="^rustic_target_changed$"):
            bindings.resolve(db_session, row)

    def test_refuses_an_enrolled_repository_whose_files_disappeared(
        self, db_session: Session, root: Path
    ) -> None:
        with pytest.raises(RusticError, match="^rustic_repository_missing$"):
            bindings.resolve(db_session, _row(rustic_id="a" * 64))

        assert list(root.iterdir()) == []


class TestTarget:
    def test_ignores_an_equivalent_endpoint_spelling(self, db_session: Session) -> None:
        plain = _connection(db_session)
        spelled = _connection(
            db_session, {"endpoint_url": "https://S3.example.test:443/"}
        )

        targets = {
            bindings.target(
                bindings.resolve(db_session, _row(connection_id=connection.id))
            )
            for connection in (plain, spelled)
        }

        assert len(targets) == 1

    def test_separates_a_local_path_from_another(
        self, db_session: Session, root: Path
    ) -> None:
        targets = {
            bindings.target(bindings.resolve(db_session, _row(location=name)))
            for name in ("offsite", "offsite2")
        }

        assert len(targets) == 2


class TestSameDisk:
    def test_warns_when_the_vault_shares_the_disk(self, root: Path) -> None:
        assert bindings.same_disk(_row()) is True

    def test_warns_when_only_the_database_shares_the_disk(
        self, root: Path, tmp_path: Path
    ) -> None:
        _overlay["data_dir"] = Path("/proc")
        _overlay["db_url"] = f"sqlite:///{tmp_path / 'vault.sqlite'}"

        assert bindings.same_disk(_row()) is True

    def test_recognizes_a_separate_disk(self, tmp_path: Path) -> None:
        _overlay["rustic_root"] = Path("/proc")

        assert bindings.same_disk(_row(location="absent")) is False

    def test_reports_s3_as_separate(self) -> None:
        assert bindings.same_disk(_row(connection_id=1)) is False

    def test_warns_when_the_disk_cannot_be_read(self, tmp_path: Path) -> None:
        loop = tmp_path / "loop"
        loop.symlink_to(loop)
        _overlay["rustic_root"] = loop

        assert bindings.same_disk(_row()) is True


class TestRequireEmpty:
    @pytest.mark.parametrize("existing", [False, True], ids=["absent", "empty"])
    def test_accepts_an_unused_folder(self, root: Path, existing: bool) -> None:
        path = root / "offsite"
        os.makedirs(path if existing else root, exist_ok=True)

        bindings.require_empty(Repository(str(path), "repository-password", {}))

        assert path.exists() is existing

    def test_creates_the_private_default_root(self, tmp_path: Path) -> None:
        _overlay["data_root"] = tmp_path
        path = tmp_path / "repositories" / "offsite"

        bindings.require_empty(Repository(str(path), "repository-password", {}))

        assert path.parent.stat().st_mode & 0o777 == 0o700

    def test_refuses_a_folder_with_contents(self, root: Path) -> None:
        kept = root / "offsite" / "kept.stl"
        kept.parent.mkdir()
        kept.write_bytes(b"solid kept")

        with pytest.raises(RusticError, match="^rustic_repository_not_empty$"):
            bindings.require_empty(
                Repository(str(kept.parent), "repository-password", {})
            )

        assert kept.read_bytes() == b"solid kept"

    def test_refuses_a_file_in_place_of_the_folder(self, root: Path) -> None:
        (root / "offsite").write_bytes(b"file")

        with pytest.raises(RusticError, match="^rustic_repository_not_empty$"):
            bindings.require_empty(
                Repository(str(root / "offsite"), "repository-password", {})
            )

    def test_refuses_a_dangling_link(self, root: Path) -> None:
        (root / "offsite").symlink_to(root / "nowhere")

        with pytest.raises(RusticError, match="^rustic_location_invalid$"):
            bindings.require_empty(
                Repository(str(root / "offsite"), "repository-password", {})
            )

    def test_never_replaces_a_missing_mount(self, tmp_path: Path) -> None:
        path = tmp_path / "unmounted" / "offsite"

        with pytest.raises(RusticError, match="^rustic_location_unavailable$"):
            bindings.require_empty(Repository(str(path), "repository-password", {}))

        assert not path.parent.exists()

    def test_refuses_an_unwritable_root(
        self, root: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(bindings.os, "access", lambda *_: False)

        with pytest.raises(RusticError, match="^rustic_location_unwritable$"):
            bindings.require_empty(
                Repository(str(root / "offsite"), "repository-password", {})
            )


class TestPauseRestoredRepositories:
    def test_pauses_a_restored_writer(self, backup_env: BackupEnv) -> None:
        with backup_env.new_session() as session:
            build_rustic_repository(session, automatic=True, revision=4)

        bindings.pause_restored_repositories(backup_env.db_file)

        with backup_env.new_session() as session:
            row = session.exec(select(RusticRepository)).one()
            assert (row.enabled, row.automatic, row.revision) == (False, False, 5)

    def test_keeps_the_pinned_identity(self, backup_env: BackupEnv) -> None:
        with backup_env.new_session() as session:
            built = build_rustic_repository(session)
            pinned = (built.target, built.rustic_id, built.password_secret)

        bindings.pause_restored_repositories(backup_env.db_file)

        with backup_env.new_session() as session:
            row = session.exec(select(RusticRepository)).one()
            assert (row.target, row.rustic_id, row.password_secret) == pinned

    def test_leaves_a_paused_repository_unchanged(self, backup_env: BackupEnv) -> None:
        with backup_env.new_session() as session:
            build_rustic_repository(session, enabled=False, revision=4)

        bindings.pause_restored_repositories(backup_env.db_file)

        with backup_env.new_session() as session:
            assert session.exec(select(RusticRepository.revision)).one() == 4

    def test_withdraws_interrupted_work(self, backup_env: BackupEnv) -> None:
        with backup_env.new_session() as session:
            repository = build_rustic_repository(session)
            session.add(
                RusticTask(
                    id="interrupted",
                    run_id="interrupted",
                    repository_id=repository.id,
                    target=repository.target,
                    revision=1,
                    action=SnapshotAction.CREATE,
                )
            )
            session.commit()

        bindings.pause_restored_repositories(backup_env.db_file)

        with backup_env.new_session() as session:
            task = session.exec(select(RusticTask)).one()
            assert task.state is SnapshotState.CANCELLED

    def test_rolls_back_when_work_cannot_be_withdrawn(
        self, backup_env: BackupEnv, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        with backup_env.new_session() as session:
            build_rustic_repository(session)

        def fail(_session: Session) -> None:
            raise RuntimeError("withdrawal failed")

        monkeypatch.setattr(tasks, "pause_restored_jobs", fail)

        with pytest.raises(RuntimeError, match="withdrawal failed"):
            bindings.pause_restored_repositories(backup_env.db_file)

        with backup_env.new_session() as session:
            assert session.exec(select(RusticRepository.enabled)).one() is True


class TestMigrationDestination:
    def test_migration_refuses_an_enrolled_repository_prefix(
        self, db_session: Session, s3_vault: None
    ) -> None:
        connection = _connection(db_session, {"root": "vault"})
        db_session.add(_row(connection_id=connection.id))
        db_session.flush()
        with pytest.raises(ValueError, match="migration_destination_roots_overlap"):
            validate_migration_destination(db_session, get_bound_backend())
