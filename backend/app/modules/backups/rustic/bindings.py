"""Where a repository lives, which credentials reach it, and what it may touch."""

from __future__ import annotations

import hashlib
import json
import os
import re
from collections.abc import Iterator
from pathlib import Path, PurePosixPath

from sqlalchemy import or_, update
from sqlalchemy.engine import URL
from sqlmodel import Session, col, create_engine, select

from app.core.config import DATA_ROOT_LAYOUT, settings
from app.db.models import (
    ExternalLibrary,
    LibrarySourceKind,
    StorageConnection,
    StorageConnectionPurpose,
)
from app.db.models.rustic import RepositoryState, RusticRepository
from app.modules.backups.backup_destination import BACKUP_PREFIX
from app.modules.storage.access_errors import storage_access_failure
from app.modules.storage.remote_deadline import operation_timeout
from app.modules.storage.s3_prefixes import S3Prefix, connection_prefix, vault_prefix
from app.modules.storage.storage_backend.runtime import get_backend
from app.modules.storage.storage_backend.s3 import S3StorageBackend
from app.modules.storage.storage_connections import (
    connection_transport,
    load_connection_config,
)
from app.modules.storage.storage_paths import (
    StoragePathOverlapError,
    canonical_path,
    paths_overlap,
    sqlite_database_path,
    validate_file_outside_roots,
    validate_path_outside_roots,
)
from app.modules.storage.storage_providers import resolve_transport
from app.modules.storage.target_identity import StorageTargetIdentity
from app.modules.storage.transports.base import TransportSpec
from app.modules.storage.transports.s3 import s3_target

from .cli import S3_LOCATION, Repository, Rustic, RusticError

_LOCATION = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}")


def resolve(session: Session, row: RusticRepository) -> Repository:
    """The exact repository a row is bound to, without contacting a remote."""
    if row.state is RepositoryState.LOCKED or row.password_secret is None:
        raise RusticError("rustic_repository_locked")
    if not _LOCATION.fullmatch(row.location):
        raise RusticError("rustic_location_invalid")
    if row.connection_id is None:
        repository = Repository(str(_local_path(row.location)), row.password_secret, {})
    else:
        options = _remote_options(session, row.connection_id, row.location)
        repository = Repository(S3_LOCATION, row.password_secret, options)
    if not row.target:
        _require_isolated(session, row, repository)
    elif row.target != target(repository):
        raise RusticError("rustic_target_changed")
    if (
        row.connection_id is None
        and row.rustic_id is not None
        and not (Path(repository.location) / "config").is_file()
    ):
        raise RusticError("rustic_repository_missing")
    return repository


def target(repo: Repository) -> str:
    """A digest of the destination that survives credential rotation."""
    if repo.location == S3_LOCATION:
        prefix = _remote_prefix(repo)
        identity = prefix.bucket
        path = prefix.path.as_posix()
    else:
        identity = StorageTargetIdentity(transport="local", endpoint="")
        path = repo.location
    payload = {"version": 1, "storage": identity.model_dump(), "path": path}
    return hashlib.sha256(
        json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def same_disk(row: RusticRepository) -> bool:
    """Whether losing one disk could take the repository and the Vault together."""
    if row.connection_id is not None:
        return False
    database = sqlite_database_path(str(settings.db_url))
    sources = [settings.data_dir] if database is None else [settings.data_dir, database]
    try:
        repository = _device(canonical_path(settings.rustic_root) / row.location)
        return any(_device(canonical_path(source)) == repository for source in sources)
    except OSError, RuntimeError:
        return True


def initialize(cli: Rustic, repo: Repository) -> str:
    """Create a repository where nothing exists, and name the one created."""
    require_empty(repo)
    return cli.init(repo)


def require_empty(repo: Repository) -> None:
    """Refuse a destination that holds anything, or whose mount is gone.

    The default root is created on first use, because the command creates only the
    repository folder itself.
    """
    if repo.location == S3_LOCATION:
        _require_empty_remote(repo)
    else:
        _require_empty_local(Path(repo.location))


def pause_restored_repositories(database_path: Path) -> None:
    """Stop a restored database from writing to repositories until reconfirmed."""
    from .jobs import pause_restored_jobs

    engine = create_engine(
        URL.create("sqlite", database=str(database_path)), hide_parameters=True
    )
    try:
        with Session(engine) as session, session.begin():
            session.exec(
                update(RusticRepository)
                .where(
                    or_(
                        col(RusticRepository.enabled),
                        col(RusticRepository.automatic),
                    )
                )
                .values(
                    enabled=False,
                    automatic=False,
                    revision=col(RusticRepository.revision) + 1,
                )
            )
            pause_restored_jobs(session)
    finally:
        engine.dispose()


def _local_path(location: str) -> Path:
    managed: dict[str, str | Path] = {
        name: getattr(settings, name)
        for name in DATA_ROOT_LAYOUT
        if name not in {"rustic_root", "secrets_key_file"}
    }
    try:
        root = validate_path_outside_roots(settings.rustic_root, managed)
        files = [Path(settings.secrets_key_file)]
        database = sqlite_database_path(str(settings.db_url))
        if database is not None:
            files.append(database)
        for file in files:
            validate_file_outside_roots(file, {"rustic_root": root})
    except StoragePathOverlapError as exc:
        raise RusticError("rustic_root_overlap") from exc
    except (OSError, RuntimeError) as exc:
        raise RusticError("rustic_location_unavailable") from exc
    path = root / location
    if path.is_symlink():
        raise RusticError("rustic_location_invalid")
    return path


def _remote_options(
    session: Session, connection_id: int, location: str
) -> dict[str, str]:
    try:
        connection = session.get(StorageConnection, connection_id)
    except ValueError as exc:
        raise RusticError("rustic_connection_invalid") from exc
    if connection is None:
        raise RusticError("rustic_connection_missing")
    if connection.kind is not LibrarySourceKind.S3:
        raise RusticError("rustic_connection_unsupported")
    if not connection.purpose.allows(StorageConnectionPurpose.BACKUP):
        raise RusticError("rustic_connection_not_backup")
    if not connection.enabled:
        raise RusticError("rustic_connection_disabled")
    try:
        spec = resolve_transport(load_connection_config(connection))
    except ValueError as exc:
        raise RusticError("rustic_connection_invalid") from exc
    return connection_transport(connection.kind).operator_options(
        _within(spec, location)
    )


def _within(spec: TransportSpec, folder: str) -> TransportSpec:
    root = f"{spec.options['root']}/{folder}"
    return spec.model_copy(update={"options": {**spec.options, "root": root}})


def _remote_prefix(repo: Repository) -> S3Prefix:
    bucket = s3_target(
        endpoint=repo.options.get("endpoint", ""), bucket=repo.options["bucket"]
    )
    return S3Prefix(bucket, PurePosixPath(repo.options["root"].strip("/")))


def _require_isolated(
    session: Session, row: RusticRepository, repo: Repository
) -> None:
    if repo.location == S3_LOCATION:
        requested = _remote_prefix(repo)
        overlaps = any(
            requested.overlaps(used) for used in _used_prefixes(session, row.id)
        )
    else:
        roots = session.exec(
            select(ExternalLibrary.root_path).where(
                ExternalLibrary.source_kind == LibrarySourceKind.MOUNTED
            )
        )
        path = Path(repo.location)
        overlaps = any(paths_overlap(path, canonical_path(root)) for root in roots)
    if overlaps:
        raise RusticError("rustic_location_overlap")


def _used_prefixes(session: Session, repository_id: str) -> Iterator[S3Prefix]:
    """Every S3 folder that already belongs to the Vault, archives or a repository."""
    backend = get_backend()
    if isinstance(backend, S3StorageBackend):
        yield vault_prefix(backend)
    if settings.backup_s3_bucket:
        yield S3Prefix(
            s3_target(
                endpoint=settings.backup_s3_endpoint_url,
                bucket=settings.backup_s3_bucket,
            ),
            PurePosixPath(BACKUP_PREFIX),
        )
    connections = {
        connection_id: _connection_prefix(LibrarySourceKind(kind), config)
        for connection_id, kind, config in session.exec(
            select(
                StorageConnection.id,
                StorageConnection.kind,
                StorageConnection.config_json,
            ).where(StorageConnection.kind == LibrarySourceKind.S3)
        )
    }
    for prefix in connections.values():
        yield S3Prefix(prefix.bucket, prefix.path / BACKUP_PREFIX)
    for connection_id, location in session.exec(
        select(RusticRepository.connection_id, RusticRepository.location).where(
            RusticRepository.id != repository_id,
            col(RusticRepository.connection_id).is_not(None),
        )
    ):
        prefix = connections[connection_id]
        yield S3Prefix(prefix.bucket, prefix.path / location)


def _connection_prefix(kind: LibrarySourceKind, config_json: str) -> S3Prefix:
    try:
        return connection_prefix(kind, config_json)
    except ValueError as exc:
        raise RusticError("rustic_connection_invalid") from exc


def _device(path: Path) -> int:
    while not path.exists():
        path = path.parent
    return path.stat().st_dev


def _require_empty_local(path: Path) -> None:
    root = path.parent
    try:
        _provision_default_root(root)
        if not root.is_dir():
            raise RusticError("rustic_location_unavailable")
        if not os.access(root, os.W_OK | os.X_OK):
            raise RusticError("rustic_location_unwritable")
        if path.is_symlink():
            raise RusticError("rustic_location_invalid")
        if path.exists() and (not path.is_dir() or any(path.iterdir())):
            raise RusticError("rustic_repository_not_empty")
    except OSError as exc:
        raise RusticError("rustic_location_unavailable") from exc


def _provision_default_root(root: Path) -> None:
    """Create the folder PrintStash owns; a configured mount is never replaced."""
    default = Path(settings.data_root) / DATA_ROOT_LAYOUT["rustic_root"]
    if root == canonical_path(default):
        root.mkdir(mode=0o700, exist_ok=True)


def _require_empty_remote(repo: Repository) -> None:
    try:
        import opendal
    except ImportError as exc:
        raise RusticError("rustic_storage_unavailable") from exc
    timeout = operation_timeout()
    try:
        operator = opendal.Operator("s3", **repo.options).layer(
            opendal.layers.TimeoutLayer(timeout=timeout, io_timeout=timeout)
        )
        occupied = any(entry.path.strip("/") for entry in operator.list("/"))
    except Exception as exc:
        failure = storage_access_failure(exc)
        code = "storage_unavailable" if failure is None else failure.problem.value
        raise RusticError(f"rustic_{code}") from exc
    if occupied:
        raise RusticError("rustic_repository_not_empty")
