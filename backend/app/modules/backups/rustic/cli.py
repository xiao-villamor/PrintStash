"""Operate encrypted repositories through the pinned Rustic executable."""

import errno
import hashlib
import json
import logging
import os
import re
import shutil
from collections.abc import Callable, Generator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Protocol

from app.runtime import process
from app.runtime.process_launcher import LAUNCH_FAILED

from . import output
from .workspace import WorkspaceUnavailable, private_workspace, write_private

logger = logging.getLogger(__name__)

SUPPORTED_VERSION = "0.12.1"
LOGICAL_PATH = "/printstash"
S3_LOCATION = "opendal:s3"
INCOMPLETE_BACKUP = 3

QUERY_SECONDS = 15 * 60
TRANSFER_SECONDS = 72 * 60 * 60
MAX_ANSWER_BYTES = 64 * 1024
MAX_LISTING_BYTES = 64 * 1024 * 1024
PRUNE = ("--json-progress", "prune")
MAX_MANIFEST_BYTES = 256 * 1024 * 1024

_S3_REQUIRED = frozenset(
    {
        "bucket",
        "root",
        "access_key_id",
        "secret_access_key",
        "disable_config_load",
        "disable_ec2_metadata",
    }
)
_S3_OPTIONAL = frozenset({"endpoint", "region", "enable_virtual_host_style"})
_INHERITED_ENVIRONMENT = (
    "SSL_CERT_FILE",
    "SSL_CERT_DIR",
    "HTTP_PROXY",
    "HTTPS_PROXY",
    "ALL_PROXY",
    "NO_PROXY",
    "http_proxy",
    "https_proxy",
    "all_proxy",
    "no_proxy",
)

_SUPPORTED_ANSWERS = frozenset(
    {f"rustic v{SUPPORTED_VERSION}".encode(), f"rustic {SUPPORTED_VERSION}".encode()}
)
_FULL_ID = re.compile(r"[0-9a-f]{64}")
_TAG = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:=/+-]{0,199}")
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")
_RUSTIC_ERROR = re.compile(rb"https://rustic\.cli\.rs/docs/errors/(C\d+)")
_SYSTEM_ERROR = re.compile(rb"\(os error (\d+)\)")
_FULL_DISK = frozenset({errno.ENOSPC, errno.EDQUOT})

_REPOSITORY_FAILURES = (
    (b"https://rustic.cli.rs/docs/errors/C002", "rustic_password_rejected"),
    (b"No repository config file found", "rustic_repository_missing"),
    (b"Config file already exists", "rustic_repository_exists"),
    (b"different chunker parameter", "rustic_repository_incompatible"),
    (b"check found errors!", "rustic_repository_damaged"),
)


class RusticError(Exception):
    """A failed operation, named by a code that is safe to store and show."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class Repository:
    location: str
    password: str = field(repr=False)
    options: dict[str, str] = field(repr=False)

    def __post_init__(self) -> None:
        if not self.password or _CONTROL.search(self.password):
            raise RusticError("rustic_password_invalid")
        if any(_CONTROL.search(value) for value in self.options.values()):
            raise RusticError("rustic_options_invalid")
        if self.location == S3_LOCATION:
            self._require_s3_options()
        elif self.options:
            raise RusticError("rustic_options_invalid")
        elif (
            not os.path.isabs(self.location)
            or os.path.normpath(self.location) != self.location
            or _CONTROL.search(self.location)
        ):
            raise RusticError("rustic_location_invalid")

    @property
    def folder(self) -> Path | None:
        """The local folder, or None for a remote repository."""
        return None if self.location == S3_LOCATION else Path(self.location)

    def _require_s3_options(self) -> None:
        names = self.options.keys()
        if not _S3_REQUIRED <= names or names - _S3_REQUIRED - _S3_OPTIONAL:
            raise RusticError("rustic_options_invalid")
        if (
            self.options["disable_config_load"] != "true"
            or self.options["disable_ec2_metadata"] != "true"
        ):
            raise RusticError("rustic_options_invalid")
        if not self.options["bucket"] or not self.options["root"].strip("/"):
            raise RusticError("rustic_location_invalid")


@dataclass(frozen=True)
class Snapshot:
    id: str
    time: datetime
    tags: tuple[str, ...]
    original: str | None
    size_bytes: int
    added_bytes: int
    error_count: int


@dataclass(frozen=True)
class Storage:
    """What a repository stores, and what an earlier prune marked for deletion."""

    stored_packs: int
    stored_bytes: int
    marked_packs: int
    marked_bytes: int
    fingerprint: str


class _Consumer(Protocol):
    def __call__(self, chunk: bytes, /) -> None: ...


def _never_cancelled() -> bool:
    return False


def _ignore_progress(done: int, total: int) -> None:
    del done, total


class Rustic:
    """Run one operation at a time under the caller's exclusive backup fence."""

    def __init__(
        self,
        cancelled: Callable[[], bool] = _never_cancelled,
        progress: Callable[[int, int], None] = _ignore_progress,
    ) -> None:
        self._cancelled = cancelled
        self._progress = progress
        self._verified_executable: str | None = None

    def version(self) -> str:
        executable = shutil.which("rustic")
        if executable is None:
            raise RusticError("rustic_unavailable")
        executable = os.path.abspath(executable)
        answer = output.Buffer(MAX_ANSWER_BYTES)
        with _failures("version", "rustic_unavailable"), private_workspace() as private:
            self._supervise(
                executable,
                ["--version"],
                private,
                answer,
                timeout=QUERY_SECONDS,
                failure="rustic_unavailable",
                operation="version",
            )
        if answer.content().strip() not in _SUPPORTED_ANSWERS:
            raise RusticError("rustic_version_unsupported")
        self._verified_executable = executable
        return SUPPORTED_VERSION

    def init(self, repo: Repository) -> str:
        _require_unused_folder(repo)
        self._run(
            "init",
            repo,
            ["init"],
            output.Buffer(MAX_ANSWER_BYTES),
            "rustic_init_failed",
        )
        return self.identity(repo)

    def identity(self, repo: Repository) -> str:
        answer = output.Buffer(MAX_ANSWER_BYTES)
        self._run(
            "identity", repo, ["cat", "config"], answer, "rustic_repository_unavailable"
        )
        with _failures("identity", "rustic_repository_unavailable"):
            return output.repository_id(answer.content())

    def backup(self, repo: Repository, source: Path, tags: tuple[str, ...]) -> str:
        if not source.is_absolute() or not source.is_dir():
            raise RusticError("rustic_source_invalid")
        if not all(_TAG.fullmatch(tag) for tag in tags):
            raise RusticError("rustic_tag_invalid")
        events = output.Events(self._progress)
        self._run(
            "backup",
            repo,
            [
                "--json-progress",
                "backup",
                "--force",
                "--host=printstash",
                "--command=printstash",
                f"--as-path={LOGICAL_PATH}",
                *(f"--tag={tag}" for tag in tags),
                "--",
                str(source),
            ],
            events,
            "rustic_backup_failed",
            timeout=TRANSFER_SECONDS,
        )
        with _failures("backup", "rustic_backup_failed"):
            snapshot_id = events.snapshot_id()
        if events.source_errors:
            raise RusticError("rustic_backup_incomplete")
        return snapshot_id

    def snapshots(self, repo: Repository) -> list[Snapshot]:
        return [_snapshot(record) for record in self._records(repo)]

    def manifest(self, repo: Repository, snapshot_id: str) -> bytes:
        answer = output.Buffer(MAX_MANIFEST_BYTES)
        self._run(
            "manifest",
            repo,
            [
                "dump",
                "--archive=content",
                f"{_full_id(snapshot_id)}:{LOGICAL_PATH}/manifest.json",
            ],
            answer,
            "rustic_manifest_unavailable",
        )
        return answer.content()

    def export(
        self, repo: Repository, snapshot_id: str, path: Path, max_bytes: int
    ) -> None:
        arguments = [
            "dump",
            "--archive=targz",
            f"{_full_id(snapshot_id)}:{LOGICAL_PATH}",
        ]
        with _new_file(path, max_bytes) as archive:
            self._run(
                "export",
                repo,
                arguments,
                archive,
                "rustic_export_failed",
                timeout=TRANSFER_SECONDS,
            )

    def check(self, repo: Repository, snapshot_id: str | None = None) -> None:
        selection = (
            ["--read-data-unused"] if snapshot_id is None else [_full_id(snapshot_id)]
        )
        self._run(
            "check",
            repo,
            ["--json-progress", "check", "--read-data", *selection],
            output.Events(self._progress),
            "rustic_check_failed",
            timeout=TRANSFER_SECONDS,
        )

    def copy(
        self,
        repo: Repository,
        target: Repository,
        snapshot_id: str,
        *,
        initialize: bool = False,
    ) -> None:
        source = self._record(repo, _full_id(snapshot_id))
        if initialize:
            self._require_absent(target)
        elif self.identity(target) == self.identity(repo):
            raise RusticError("rustic_copy_same_repository")
        self._run(
            "copy",
            repo,
            [
                "--json-progress",
                "copy",
                *(["--init"] if initialize else []),
                source.id,
            ],
            output.Events(self._progress),
            "rustic_copy_failed",
            target=target,
            timeout=TRANSFER_SECONDS,
        )
        expected = source.id if source.original is None else source.original
        if not any(
            record.original == expected and record.tree == source.tree
            for record in self._records(target)
        ):
            raise RusticError("rustic_copy_unconfirmed")

    def forget(self, repo: Repository, snapshot_ids: tuple[str, ...]) -> None:
        if not snapshot_ids:
            raise RusticError("rustic_snapshot_required")
        requested = {_full_id(snapshot_id) for snapshot_id in snapshot_ids}
        present = requested & {record.id for record in self._records(repo)}
        if not present:
            return
        self._run(
            "forget",
            repo,
            ["forget", "--json", *sorted(present)],
            output.Buffer(MAX_LISTING_BYTES),
            "rustic_forget_failed",
        )
        if requested & {record.id for record in self._records(repo)}:
            raise RusticError("rustic_forget_unconfirmed")

    def storage(self, repo: Repository) -> Storage:
        answer = output.Buffer(MAX_ANSWER_BYTES)
        self._run(
            "storage", repo, ["repoinfo", "--json"], answer, "rustic_listing_failed"
        )
        with _failures("storage", "rustic_listing_failed"):
            return _storage(output.storage_report(answer.content()))

    def rehearse_prune(self, repo: Repository) -> None:
        """Let Rustic plan the exact prune without writing anything."""
        self._run(
            "prune rehearsal",
            repo,
            [*PRUNE, "--dry-run", "--log-level-dryrun=error"],
            output.Events(self._progress),
            "rustic_prune_preview_failed",
            timeout=TRANSFER_SECONDS,
        )

    def prune(self, repo: Repository) -> None:
        self._run(
            "prune",
            repo,
            [*PRUNE],
            output.Events(self._progress),
            "rustic_prune_failed",
            timeout=TRANSFER_SECONDS,
        )

    def _records(self, repo: Repository) -> list[output.SnapshotRecord]:
        return self._list(repo, [], "rustic_listing_failed")

    def _record(self, repo: Repository, snapshot_id: str) -> output.SnapshotRecord:
        records = self._list(repo, [snapshot_id], "rustic_snapshot_unavailable")
        if [record.id for record in records] != [snapshot_id]:
            raise RusticError("rustic_snapshot_unavailable")
        return records[0]

    def _list(
        self, repo: Repository, selection: list[str], failure: str
    ) -> list[output.SnapshotRecord]:
        answer = output.Buffer(MAX_LISTING_BYTES)
        self._run(
            "snapshots", repo, ["snapshots", "--json", *selection], answer, failure
        )
        with _failures("snapshots", failure):
            return output.snapshot_records(answer.content())

    def _require_absent(self, repo: Repository) -> None:
        _require_unused_folder(repo)
        try:
            self.identity(repo)
        except RusticError as error:
            if error.code == "rustic_repository_missing":
                return
            if error.code != "rustic_password_rejected":
                raise
        raise RusticError("rustic_repository_exists")

    def _run(
        self,
        operation: str,
        repo: Repository,
        arguments: list[str],
        consume: _Consumer,
        failure: str,
        *,
        target: Repository | None = None,
        timeout: float = QUERY_SECONDS,
    ) -> None:
        if self._verified_executable is None:
            self.version()
        assert self._verified_executable is not None
        with _failures(operation, failure), private_workspace() as private:
            command = ["-P", _write_profile(private, "source", repo), *arguments]
            if target is not None:
                command += ["--target", _write_profile(private, "target", target)]
            self._supervise(
                self._verified_executable,
                command,
                private,
                consume,
                timeout=timeout,
                failure=failure,
                operation=operation,
            )

    def _supervise(
        self,
        executable: str,
        arguments: list[str],
        private: Path,
        consume: _Consumer,
        *,
        timeout: float,
        failure: str,
        operation: str,
    ) -> None:
        result = process.supervise(
            executable,
            arguments,
            environment=_environment(os.environ, private),
            directory=private,
            timeout=timeout,
            cancelled=self._cancelled,
            consume=consume,
        )
        if result.status:
            code = _failure_code(operation, result, failure)
            logger.warning(
                "rustic %s failed as %s (exit %d, rustic errors %s, system errors %s)",
                operation,
                code,
                result.status,
                _identifiers(_RUSTIC_ERROR, result.diagnostics),
                _identifiers(_SYSTEM_ERROR, result.diagnostics),
            )
            raise RusticError(code)


class _Archive:
    def __init__(self, descriptor: int, limit: int) -> None:
        self._descriptor = descriptor
        self._remaining = limit
        self.written = 0

    def __call__(self, chunk: bytes, /) -> None:
        if len(chunk) > self._remaining:
            raise RusticError("rustic_export_too_large")
        self._remaining -= len(chunk)
        view = memoryview(chunk)
        try:
            while view:
                written = os.write(self._descriptor, view)
                self.written += written
                view = view[written:]
        except OSError as error:
            raise _export_failure(error) from error


@contextmanager
def _new_file(path: Path, limit: int) -> Generator[_Archive]:
    """Publish ``path`` only when the body completes and its bytes are durable."""
    try:
        descriptor = os.open(
            path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600
        )
    except FileExistsError as error:
        raise RusticError("rustic_export_exists") from error
    except OSError as error:
        raise _export_failure(error) from error
    try:
        try:
            archive = _Archive(descriptor, limit)
            yield archive
            if not archive.written:
                raise RusticError("rustic_output_invalid")
            _sync(descriptor)
        finally:
            os.close(descriptor)
        folder = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            _sync(folder)
        finally:
            os.close(folder)
    except BaseException:
        path.unlink(missing_ok=True)
        raise


def _sync(descriptor: int) -> None:
    try:
        os.fsync(descriptor)
    except OSError as error:
        raise _export_failure(error) from error


def _export_failure(error: OSError) -> RusticError:
    return RusticError(
        "rustic_storage_full" if error.errno in _FULL_DISK else "rustic_export_failed"
    )


@contextmanager
def _failures(operation: str, failure: str) -> Generator[None]:
    """Translate process and decoding failures without carrying raw output."""
    try:
        yield
    except process.Cancelled:
        code = "rustic_cancelled"
    except process.TimedOut:
        code = "rustic_timeout"
    except process.NotStarted:
        code = "rustic_unavailable"
    except WorkspaceUnavailable:
        code = "rustic_workspace_unavailable"
    except output.OutputTooLarge:
        code = "rustic_output_too_large"
    except output.InvalidOutput:
        code = "rustic_output_invalid"
    else:
        return
    logger.warning("rustic %s stopped as %s", operation, code)
    raise RusticError(code)


def _failure_code(operation: str, result: process.Exit, failure: str) -> str:
    if result.status == LAUNCH_FAILED:
        return "rustic_unavailable"
    if operation == "backup" and result.status == INCOMPLETE_BACKUP:
        return "rustic_backup_incomplete"
    for evidence, code in _REPOSITORY_FAILURES:
        if evidence in result.diagnostics:
            return code
    if _FULL_DISK & {int(n) for n in _SYSTEM_ERROR.findall(result.diagnostics)}:
        return "rustic_storage_full"
    return failure


def _identifiers(pattern: re.Pattern[bytes], diagnostics: bytes) -> list[str]:
    return sorted({match.decode() for match in pattern.findall(diagnostics)})


def _full_id(snapshot_id: str) -> str:
    if not _FULL_ID.fullmatch(snapshot_id):
        raise RusticError("rustic_snapshot_id_invalid")
    return snapshot_id


def _snapshot(record: output.SnapshotRecord) -> Snapshot:
    return Snapshot(
        id=record.id,
        time=record.time.astimezone(UTC).replace(tzinfo=None),
        tags=record.tags,
        original=record.original,
        size_bytes=record.summary.total_bytes_processed,
        added_bytes=record.summary.data_added_packed,
        error_count=record.summary.error_count,
    )


def _storage(report: output.StorageReport) -> Storage:
    packs = [usage for usage in report.files.repo if usage.tpe == "pack"]
    if len(packs) != 1:
        raise output.InvalidOutput
    return Storage(
        stored_packs=packs[0].count,
        stored_bytes=packs[0].size,
        marked_packs=sum(usage.count for usage in report.index.packs_delete),
        marked_bytes=sum(usage.size for usage in report.index.blobs_delete),
        fingerprint=hashlib.sha256(report.model_dump_json().encode()).hexdigest(),
    )


def _require_unused_folder(repo: Repository) -> None:
    folder = repo.folder
    if folder is None:
        return
    try:
        if not folder.parent.is_dir():
            raise RusticError("rustic_location_unavailable")
        with os.scandir(folder) as members:
            names = {member.name for member in members}
    except FileNotFoundError:
        return
    except OSError as error:
        raise RusticError("rustic_location_unavailable") from error
    if "config" in names:
        raise RusticError("rustic_repository_exists")
    if names:
        raise RusticError("rustic_repository_not_empty")


def _write_profile(private: Path, name: str, repo: Repository) -> str:
    """Write the only profile Rustic reads and return its absolute name."""
    location = repo.location if repo.folder is None else f"local:{repo.location}"
    lines = [
        "[global]",
        'log-level = "error"',
        'progress-interval = "1s"',
        "[repository]",
        f"repository = {_quoted(location)}",
        f"password = {_quoted(repo.password)}",
        "no-cache = true",
        "[repository.options]",
        *(f"{key} = {_quoted(value)}" for key, value in sorted(repo.options.items())),
    ]
    profile = private / name
    write_private(profile.with_suffix(".toml"), "\n".join(lines) + "\n")
    return str(profile)


def _quoted(value: str) -> str:
    return json.dumps(value, ensure_ascii=False)


def _environment(ambient: Mapping[str, str], private: Path) -> dict[str, str]:
    inherited = {
        name: ambient[name] for name in _INHERITED_ENVIRONMENT if name in ambient
    }
    return {
        **inherited,
        "HOME": str(private),
        "TMPDIR": str(private),
        "TZ": "UTC",
        "LC_ALL": "C.UTF-8",
    }
