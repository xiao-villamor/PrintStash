"""Durable restoration journal and database commit markers."""

from __future__ import annotations

import json
import os
import secrets
from collections.abc import Mapping, Set
from dataclasses import dataclass, field
from pathlib import Path
from uuid import uuid4

from sqlalchemy.engine import URL
from sqlmodel import Session, create_engine, delete, select

from app.core.config import settings
from app.core.logging import get_logger
from app.db.models import LibraryRevision, RestoreMarker
from app.db.session import get_session_factory
from app.modules.backups.backup.restore_staging import StagedBlob
from app.modules.storage.storage_backend.contracts import CreationReceipt
from app.modules.storage.storage_backend.io import fsync_directory
from app.modules.storage.storage_backend.runtime import get_backend
from app.modules.storage.storage_ownership import provider_ref_for_backend
from app.runtime.maintenance import RestoreConflictError

logger = get_logger(__name__)

_RESTORE_JOURNAL_VERSION = 2

_TAIL_BLOCK = 4096


@dataclass(frozen=True)
class AppliedBlob:
    """One file this restore created or adopted, with the proof it holds."""

    key: str
    receipt: CreationReceipt
    sha256: str
    generation: int


@dataclass
class RestoreJournalState:
    """What the records of a journal prove about the restore that writes it.

    It changes only by learning a record: one read from the journal, or one the
    journal has just taken. So it never claims a transition the disk does not have.
    """

    started: dict[str, object]
    _intents: dict[str, dict[str, object]] = field(default_factory=dict, init=False)
    _published: dict[str, dict[str, object]] = field(default_factory=dict, init=False)
    _generations: dict[str, int] = field(default_factory=dict, init=False)
    _cache_paths: set[str] = field(default_factory=set, init=False)
    _database_swap_intent: bool = field(default=False, init=False)
    _database_active: bool = field(default=False, init=False)
    _complete: bool = field(default=False, init=False)

    @property
    def intents(self) -> Mapping[str, dict[str, object]]:
        """The open announcement of each file."""
        return self._intents

    @property
    def published(self) -> Mapping[str, dict[str, object]]:
        """The proof of each announced file that was put in place."""
        return self._published

    @property
    def cache_paths(self) -> Set[str]:
        return self._cache_paths

    @property
    def database_swap_intent(self) -> bool:
        return self._database_swap_intent

    @property
    def database_active(self) -> bool:
        return self._database_active

    @property
    def complete(self) -> bool:
        return self._complete

    def intends(self, blob: StagedBlob) -> bool:
        """Whether the open intent for this key describes exactly these bytes."""
        intent = self.intents.get(blob.key)
        return intent is not None and _journal_intent_matches(intent, blob)

    def generation_of(self, key: str) -> int:
        """The generation of the open intent for this key."""
        return _journal_generation(self.intents[key])

    def next_generation_of(self, key: str) -> int:
        """The generation this key gets when it is announced again."""
        return self._generations.get(key, 0) + 1

    def unproven_keys(self) -> set[str]:
        """The files that were announced and may be half written."""
        return self._intents.keys() - self._published.keys()

    def proves_exactly(self, blobs: list[StagedBlob]) -> bool:
        """Whether these files, and no others, were put in place."""
        return self._published.keys() == {blob.key for blob in blobs}

    def restores_archive(self, archive_sha256: str | None) -> bool:
        """Whether this is the archive the restore began with."""
        expected = self.started.get("archive_sha256")
        return isinstance(expected, str) and archive_sha256 == expected

    def _learn(self, event: dict[str, object]) -> None:
        """Take in one valid record.

        A complete record proves an announced swap even without its acknowledgement.
        Up to 0.17.1 a swap that SQLite reported as failed was never acknowledged.
        """
        name = event["event"]
        key = str(event.get("key"))
        if name == "cache_pinned":
            self._cache_paths.add(str(event["cache_path"]))
        elif name == "intent":
            self._intents[key] = event
            self._generations[key] = _journal_generation(event)
        elif name == "published":
            self._published[key] = event
        elif name == "retracted":
            self._intents.pop(key, None)
            self._published.pop(key, None)
        elif name == "database_swap_intent":
            self._database_swap_intent = True
        elif name == "database_active":
            self._database_active = True
        elif name == "complete":
            self._database_active = self._database_swap_intent
            self._complete = True


def _journal_has_mutation_evidence(
    state: RestoreJournalState,
) -> bool:
    """Return whether a restore journal must remain for recovery.

    A validated journal containing only ``started`` (and an optional cache pin)
    cannot have authorized a storage write or database swap. It is therefore
    safe to remove after deterministic preflight rejection.
    """
    return bool(
        state.intents
        or state.published
        or state.database_swap_intent
        or state.database_active
        or state.complete
    )


def _restore_provider_ref(
    blobs: list[StagedBlob] | None = None,
) -> str:
    """Return the current vault destination identity for restore journaling.

    Remote adapters derive this from their immutable endpoint/configuration.
    The journal is checked before the archive is staged on resume, so it must
    use an adapter-level identity that does not depend on discovering blob
    namespaces from the archive. Local v1 recovery remains the compatibility
    path for historical journals without this field.
    """
    backend = get_backend()
    del blobs
    return provider_ref_for_backend(backend)


def _finished_records(raw: bytes) -> bytes:
    """Drop a last record whose append never finished.

    An append returns only once its record is durable, and nothing the record
    announces happens before that. Half a record therefore says that the restore
    stopped at the previous one. No proper prefix of a JSON object is JSON, so a
    record that only lacks its newline is whole. Bytes that do not begin a record
    are damage, and stay for the parser to refuse.
    """
    finished, newline, tail = raw.rpartition(b"\n")
    if not tail.startswith(b"{"):
        return raw
    try:
        json.loads(tail.decode("utf-8"))
    except ValueError:
        return finished + newline
    return raw


def journal_never_started(path: Path) -> bool:
    """Whether the process died before its first record, so before any change."""
    return not _finished_records(path.read_bytes())


def discard_unstarted_journals(directory: Path) -> None:
    """Remove journals whose restore stopped before announcing anything.

    Only for a caller that knows no other restore is running: the first process of
    an installation as it starts, or the restore that holds the fence.
    """
    for path in directory.glob(".restore-*.journal"):
        if journal_never_started(path):
            remove_restore_journal(path)


def _last_line(fd: int) -> bytes:
    """The end of a journal, back to a newline, so any unfinished record is whole.

    A restore appends twice per file, so an append must not read what the others
    wrote. After a finished record this is only its newline.
    """
    end = os.fstat(fd).st_size
    line = os.pread(fd, 1, max(end - 1, 0))
    if line == b"\n":
        return line
    start = max(end - 1, 0)
    while start and b"\n" not in line:
        size = min(_TAIL_BLOCK, start)
        start -= size
        line = os.pread(fd, size, start) + line
    return line


def _append_restore_journal(path: Path, event: dict[str, object]) -> None:
    """Durably append one restore transition before proceeding.

    An earlier append may have failed halfway, in this process or a dead one. Its
    half record is removed first, so no two records ever share a line.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = (json.dumps(event, sort_keys=True) + "\n").encode("utf-8")
    fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_APPEND, 0o600)
    try:
        existing = _last_line(fd)
        finished = _finished_records(existing)
        if finished != existing:
            os.ftruncate(fd, os.fstat(fd).st_size - len(existing) + len(finished))
        if finished and not finished.endswith(b"\n"):
            payload = b"\n" + payload
        written = 0
        while written < len(payload):
            written += os.write(fd, payload[written:])
        os.fsync(fd)
    finally:
        os.close(fd)
    fsync_directory(path.parent)


def remove_restore_journal(path: Path) -> None:
    """Remove a journal that has nothing left to recover.

    Once it is gone the removal stands, synced or not. A power cut may bring it
    back, and then it says again what a retry already knows how to finish.
    """
    path.unlink(missing_ok=True)
    try:
        fsync_directory(path.parent)
    except OSError:
        logger.warning("restore journal removal is not synced", exc_info=True)


def abandon_restore_journal(path: Path, state: RestoreJournalState) -> None:
    """Remove the journal of a restore that failed before it changed anything."""
    if not _journal_has_mutation_evidence(state):
        remove_restore_journal(path)


def stage_restore_marker(
    database_path: Path,
    backup_id: str,
    *,
    operation_nonce: str,
    archive_sha256: str,
) -> None:
    """Commit the PONR marker into the private database before swapping it."""
    engine = create_engine(URL.create("sqlite", database=str(database_path)))
    try:
        with Session(engine) as session:
            authority = session.get(LibraryRevision, 1)
            if authority is None:
                raise RuntimeError("restore_library_revision_missing")
            # A snapshot copies its counters and epoch. Renew the incarnation
            # in the same private transaction as the publication marker so a
            # physical restore cannot reuse an earlier browse/access stamp.
            # Forward recovery of an already-active marker skips this stage.
            authority.epoch = uuid4().hex
            session.add(authority)
            # Markers are operation evidence, not a historical restore log.
            # Remove stale rows copied from an older backup before inserting
            # this operation's marker, avoiding a false active result when the
            # same backup is restored again.
            session.exec(delete(RestoreMarker))
            session.add(
                RestoreMarker(
                    backup_id=backup_id,
                    operation_nonce=operation_nonce,
                    archive_sha256=archive_sha256,
                    state="database_active",
                )
            )
            session.commit()
    finally:
        engine.dispose()
    fd = os.open(database_path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def stage_marker_of(state: RestoreJournalState, database_path: Path) -> None:
    """Put into a private database the marker that will prove this journal's swap."""
    stage_restore_marker(
        database_path,
        str(state.started["backup_id"]),
        operation_nonce=str(state.started["operation_nonce"]),
        archive_sha256=str(state.started["archive_sha256"]),
    )


def _active_restore_marker(
    backup_id: str,
    *,
    operation_nonce: str | None = None,
    archive_sha256: str | None = None,
) -> bool | None:
    """Read the active DB's marker; ``None`` means the state is unknowable."""
    # Backup id is a routing label, not an ownership proof. Never query on it
    # alone: an older database can contain a marker for a different object
    # with the same id.
    if operation_nonce is None or archive_sha256 is None:
        return None
    try:
        with get_session_factory().session() as session:
            statement = select(RestoreMarker).where(
                RestoreMarker.backup_id == backup_id
            )
            statement = statement.where(
                RestoreMarker.operation_nonce == operation_nonce,
                RestoreMarker.archive_sha256 == archive_sha256,
            )
            marker = session.exec(statement).first()
            return marker is not None and marker.state == "database_active"
    except Exception:
        logger.exception(
            "unable to prove restored database marker", extra={"backup_id": backup_id}
        )
        return None


def marker_is_active(state: RestoreJournalState) -> bool | None:
    """Whether the live database is the one this journal's restore swapped in.

    ``None`` means the state is unknowable. An un-upgraded v1 journal has no
    nonce, so it can never prove a marker.
    """
    nonce = state.started.get("operation_nonce")
    archive_sha256 = state.started.get("archive_sha256")
    if not isinstance(nonce, str) or not isinstance(archive_sha256, str):
        return None
    return _active_restore_marker(
        str(state.started.get("backup_id", "")),
        operation_nonce=nonce,
        archive_sha256=archive_sha256,
    )


def load_restore_journal(path: Path) -> RestoreJournalState:
    """Read what a journal proves, or refuse one that no restore could write.

    Up to 0.17.1 a restore whose swap SQLite reported as failed wrote ``complete``
    without ``database_active``. It had asked the marker first, so ``complete``
    after a swap intent stands for both. A retry asks the marker again before it
    believes either.
    """
    try:
        raw_lines = _finished_records(path.read_bytes()).splitlines()
        events = [json.loads(line.decode("utf-8")) for line in raw_lines]
    except (OSError, ValueError, UnicodeDecodeError) as exc:
        raise RestoreConflictError("restore_journal_invalid") from exc
    if not events or any(not isinstance(event, dict) for event in events):
        raise RestoreConflictError("restore_journal_invalid")
    raw_started = events[0]
    if raw_started.get("event") != "started":
        raise RestoreConflictError("restore_journal_invalid")
    if raw_started.get("version") not in {
        1,
        _RESTORE_JOURNAL_VERSION,
    }:
        raise RestoreConflictError("restore_journal_invalid")
    started = dict(raw_started)
    upgrade_events = [
        event for event in events[1:] if event.get("event") == "journal_upgrade"
    ]
    if raw_started.get("version") == _RESTORE_JOURNAL_VERSION:
        if upgrade_events:
            raise RestoreConflictError("restore_journal_invalid")
        nonce = started.get("operation_nonce")
        archive_sha = started.get("archive_sha256")
        if (
            not isinstance(nonce, str)
            or len(nonce) != 64
            or any(char not in "0123456789abcdef" for char in nonce)
            or not isinstance(archive_sha, str)
            or len(archive_sha) != 64
            or any(char not in "0123456789abcdef" for char in archive_sha)
            or (
                started.get("provider_ref") is not None
                and (
                    not isinstance(started.get("provider_ref"), str)
                    or len(str(started.get("provider_ref"))) != 64
                    or any(
                        char not in "0123456789abcdef"
                        for char in str(started.get("provider_ref"))
                    )
                )
            )
        ):
            raise RestoreConflictError("restore_journal_invalid")
    upgrade_index: int | None = None
    if raw_started.get("version") == 1 and upgrade_events:
        # v1 journals predate the database marker. Once an upgrade is present,
        # every subsequent proof is bound to the newly generated nonce *and*
        # the original archive hash. The effective state is v2 even though the
        # immutable first line remains v1 for forensic compatibility.
        if len(upgrade_events) != 1:
            raise RestoreConflictError("restore_journal_invalid")
        upgrade = upgrade_events[0]
        upgrade_index = next(
            (index for index, event in enumerate(events) if event is upgrade), None
        )
        if upgrade_index is None:
            raise RestoreConflictError("restore_journal_invalid")
        nonce = upgrade.get("operation_nonce")
        archive_sha = upgrade.get("archive_sha256")
        provider_ref = upgrade.get("provider_ref")
        if (
            upgrade.get("backup_id") != raw_started.get("backup_id")
            or upgrade.get("from_version") != 1
            or upgrade.get("to_version") != _RESTORE_JOURNAL_VERSION
            or not isinstance(nonce, str)
            or len(nonce) != 64
            or any(char not in "0123456789abcdef" for char in nonce)
            or not isinstance(archive_sha, str)
            or len(archive_sha) != 64
            or any(char not in "0123456789abcdef" for char in archive_sha)
            or raw_started.get("archive_sha256") != archive_sha
            or (
                provider_ref is not None
                and (
                    not isinstance(provider_ref, str)
                    or len(provider_ref) != 64
                    or any(char not in "0123456789abcdef" for char in provider_ref)
                )
            )
        ):
            raise RestoreConflictError("restore_journal_invalid")
        started["version"] = _RESTORE_JOURNAL_VERSION
        started["operation_nonce"] = nonce
        started["archive_sha256"] = archive_sha
        if provider_ref is not None:
            started["provider_ref"] = provider_ref
    state = RestoreJournalState(started)
    for event_index, event in enumerate(events[1:], start=1):
        event_name = event.get("event")
        if state.complete:
            raise RestoreConflictError("restore_journal_invalid")
        if raw_started.get("version") == _RESTORE_JOURNAL_VERSION and event_name in {
            "database_swap_intent",
            "database_active",
            "complete",
        }:
            if any(
                event.get(field) != started.get(field)
                for field in (
                    "backup_id",
                    "operation_nonce",
                    "archive_sha256",
                    "provider_ref",
                )
            ):
                raise RestoreConflictError("restore_journal_invalid")
        # A v1 journal may have durable blob intent/publication transitions
        # before the process is upgraded.  Database swap evidence did not
        # exist in v1, however, so accepting it before the upgrade would let
        # a stale backup-id-only marker masquerade as this operation.  Once
        # the upgrade record is present, all database evidence must carry the
        # projected nonce and immutable archive hash checked above.
        if (
            raw_started.get("version") == 1
            and event_name in {"database_swap_intent", "database_active"}
            and (upgrade_index is None or event_index < upgrade_index)
        ):
            raise RestoreConflictError("restore_journal_invalid")
        if event_name == "database_swap_intent":
            if (
                state.database_swap_intent
                or state.unproven_keys()
                or event.get("backup_id") != started.get("backup_id")
                or event.get("operation_nonce") != started.get("operation_nonce")
                or event.get("archive_sha256") != started.get("archive_sha256")
                or (
                    started.get("provider_ref") is not None
                    and event.get("provider_ref") != started.get("provider_ref")
                )
            ):
                raise RestoreConflictError("restore_journal_invalid")
            state._learn(event)
            continue
        if event_name == "journal_upgrade":
            # Validated above, and a second upgrade was rejected there.
            continue
        if event_name == "cache_pinned":
            cache_path = event.get("cache_path")
            if not isinstance(cache_path, str) or not cache_path:
                raise RestoreConflictError("restore_journal_invalid")
            if raw_started.get("version") == _RESTORE_JOURNAL_VERSION and any(
                event.get(field) != started.get(field)
                for field in (
                    "backup_id",
                    "operation_nonce",
                    "archive_sha256",
                    "provider_ref",
                )
            ):
                raise RestoreConflictError("restore_journal_invalid")
            if cache_path in state.cache_paths:
                raise RestoreConflictError("restore_journal_invalid")
            state._learn(event)
            continue
        if event_name == "database_active":
            if (
                not state.database_swap_intent
                or state.database_active
                or event.get("backup_id") != started.get("backup_id")
                or event.get("operation_nonce") != started.get("operation_nonce")
                or event.get("archive_sha256") != started.get("archive_sha256")
                or event.get("provider_ref") != started.get("provider_ref")
            ):
                raise RestoreConflictError("restore_journal_invalid")
            state._learn(event)
            continue
        if event_name not in {"intent", "published", "retracted", "complete"}:
            raise RestoreConflictError("restore_journal_invalid")
        # A v2 journal (or a v1 journal after its explicit upgrade) binds every
        # subsequent blob lifecycle transition to the same current provider.
        # Historical v1 transitions before the upgrade remain readable so local
        # recovery can proceed forward without replaying them.
        if (
            started.get("provider_ref") is not None
            and (
                raw_started.get("version") == _RESTORE_JOURNAL_VERSION
                or upgrade_index is None
                or event_index > upgrade_index
            )
            and event.get("provider_ref") != started.get("provider_ref")
        ):
            raise RestoreConflictError("restore_journal_invalid")
        if event_name == "complete":
            if raw_started.get("version") != 1 and not state.database_swap_intent:
                raise RestoreConflictError("restore_journal_invalid")
            state._learn(event)
            continue
        if state.database_swap_intent:
            raise RestoreConflictError("restore_journal_invalid")
        key = event.get("key")
        generation = event.get("generation")
        if not isinstance(key, str) or not isinstance(generation, int):
            raise RestoreConflictError("restore_journal_invalid")
        if event_name == "intent":
            if key in state.intents or generation != state.next_generation_of(key):
                raise RestoreConflictError("restore_journal_invalid")
            state._learn(event)
            continue
        active_intent = state.intents.get(key)
        if active_intent is None or active_intent.get("generation") != generation:
            raise RestoreConflictError("restore_journal_invalid")
        if event_name == "published" and key in state.published:
            raise RestoreConflictError("restore_journal_invalid")
        state._learn(event)
    return state


def load_resumable_journal(path: Path) -> RestoreJournalState:
    """Load the journal of an interrupted restore that this vault can resume.

    A changed remote endpoint must never resume a journal against the same keys
    on a different provider.
    """
    try:
        state = load_restore_journal(path)
        provider_ref = state.started.get("provider_ref")
        if provider_ref is not None and provider_ref != _restore_provider_ref():
            raise RestoreConflictError("restore_storage_provider_changed")
        if state.started.get("version") == 1 and get_backend().backend_name != "local":
            raise RestoreConflictError("restore_journal_mismatch")
    except RestoreConflictError:
        raise
    except Exception as exc:
        raise RestoreConflictError("restore_storage_provider_unknown") from exc
    return state


def pins_cache(path: str) -> bool:
    """Return whether an unresolved restore names this exact cache locator.

    Arbitrary or malformed text is not ownership evidence for a cache. It may
    keep restore maintenance fail-closed, but it must not pin an unrelated
    derivative forever. An unreadable journal directory is already fail-closed
    for restore; retaining the cache is the safe choice for reconciliation too.
    """
    try:
        journals = settings.backup_dir.glob(".restore-*.journal")
        for journal in journals:
            try:
                state = load_restore_journal(journal)
            except RestoreConflictError:
                continue
            if str(path) in state.cache_paths:
                return True
        return False
    except OSError:
        return True


def prepare_restore_journal(
    path: Path,
    *,
    backup_id: str,
    archive_sha256: str,
    blobs: list[StagedBlob],
    operation_nonce: str | None = None,
) -> RestoreJournalState:
    operation_nonce = operation_nonce or secrets.token_hex(32)
    discard_unstarted_journals(path.parent)
    for other in path.parent.glob(".restore-*.journal"):
        if other != path:
            raise RestoreConflictError("restore_incomplete_other_backup")
    backend = get_backend()
    current_provider_ref = _restore_provider_ref(blobs)
    expected_start: dict[str, object] = {
        "event": "started",
        "version": _RESTORE_JOURNAL_VERSION,
        "backup_id": backup_id,
        "archive_sha256": archive_sha256,
        "operation_nonce": operation_nonce,
        "backend": backend.backend_name,
        "namespaces": sorted({blob.namespace for blob in blobs}),
        "provider_ref": current_provider_ref,
    }
    if not path.exists():
        state = RestoreJournalState(expected_start)
        try:
            _append_restore_journal(path, expected_start)
        except Exception:
            abandon_restore_journal(path, state)
            raise
        return state
    state = load_restore_journal(path)
    if state.started.get("version") == 1 and state.complete:
        # A legacy terminal journal has no nonce-bound marker proof. It is
        # forensic evidence only and must never be projected into a resumable
        # v2 operation.
        raise RestoreConflictError("restore_journal_terminal")
    if state.started.get("version") == _RESTORE_JOURNAL_VERSION:
        existing_nonce = state.started.get("operation_nonce")
        if isinstance(existing_nonce, str):
            expected_start["operation_nonce"] = existing_nonce
    if state.started != expected_start:
        # v1 had no DB swap intent/marker. Upgrade only a journal whose
        # identity and archive hash are an exact match, and keep its existing
        # events for forward-only resume.
        legacy_identity = {
            key: state.started.get(key)
            for key in expected_start
            if key not in {"version", "operation_nonce", "provider_ref"}
        }
        expected_identity = {
            key: expected_start[key]
            for key in expected_start
            if key not in {"version", "operation_nonce", "provider_ref"}
        }
        # v1 journals have no provider binding. They can be resumed safely only
        # against the local backend, whose storage identity is the filesystem
        # root and whose legacy journal already pins its namespace list. A
        # remote v1 journal must be explicitly re-created/adopted rather than
        # guessing which endpoint owns its keys.
        if (
            state.started.get("version") != 1
            or legacy_identity != expected_identity
            or backend.backend_name != "local"
        ):
            raise RestoreConflictError("restore_journal_mismatch")
        _append_restore_journal(
            path,
            {
                "event": "journal_upgrade",
                "backup_id": backup_id,
                "from_version": 1,
                "to_version": _RESTORE_JOURNAL_VERSION,
                "operation_nonce": operation_nonce,
                "archive_sha256": archive_sha256,
                "provider_ref": current_provider_ref,
            },
        )
        # Re-read so callers use the effective v2 identity immediately. A
        # stale v1 state must never perform a backup-id-only marker lookup.
        state = load_restore_journal(path)
    expected_keys = {blob.key for blob in blobs}
    if not set(state.intents).issubset(expected_keys) or not set(
        state.published
    ).issubset(expected_keys):
        raise RestoreConflictError("restore_journal_invalid")
    by_key = {blob.key: blob for blob in blobs}
    if any(
        not _journal_intent_matches(event, by_key[key])
        for key, event in state.intents.items()
    ):
        raise RestoreConflictError("restore_journal_mismatch")
    return state


def _journal_intent_matches(event: dict[str, object], blob: StagedBlob) -> bool:
    generation = event.get("generation")
    required = {
        "event": "intent",
        "key": blob.key,
        "size": blob.size,
        "sha256": blob.sha256,
        "namespace": blob.namespace,
        "generation": generation,
    }
    return isinstance(generation, int) and all(
        event.get(key) == value for key, value in required.items()
    )


def _journal_generation(event: dict[str, object]) -> int:
    generation = event.get("generation")
    if not isinstance(generation, int):
        raise RestoreConflictError("restore_journal_invalid")
    return generation


def _receipt_from_event(event: dict[str, object]) -> CreationReceipt:
    key = event.get("key")
    size = event.get("size")
    token = event.get("token")
    backend = event.get("backend")
    namespace = event.get("namespace")
    etag = event.get("etag")
    version_id = event.get("version_id")
    device = event.get("device")
    inode = event.get("inode")
    ctime_ns = event.get("ctime_ns")
    if (
        not isinstance(key, str)
        or not isinstance(size, int)
        or not isinstance(token, str)
        or not isinstance(backend, str)
        or not isinstance(namespace, str)
        or (etag is not None and not isinstance(etag, str))
        or (version_id is not None and not isinstance(version_id, str))
        or (device is not None and not isinstance(device, int))
        or (inode is not None and not isinstance(inode, int))
        or (ctime_ns is not None and not isinstance(ctime_ns, int))
    ):
        raise RestoreConflictError("restore_journal_invalid")
    return CreationReceipt(
        key=key,
        size=size,
        token=token,
        backend=backend,
        namespace=namespace,
        etag=etag,
        version_id=version_id,
        device=device,
        inode=inode,
        ctime_ns=ctime_ns,
    )


def published_receipt(event: dict[str, object], blob: StagedBlob) -> CreationReceipt:
    """The receipt a journal kept for a file, refused when it is another file's."""
    receipt = _receipt_from_event(event)
    if (
        receipt.key != blob.key
        or receipt.size != blob.size
        or receipt.namespace != blob.namespace
        or event.get("sha256") != blob.sha256
    ):
        raise RestoreConflictError("restore_journal_mismatch")
    return receipt


def _journal_binding(started: dict[str, object]) -> dict[str, object]:
    binding = {
        "backup_id": started["backup_id"],
        "operation_nonce": started["operation_nonce"],
        "archive_sha256": started["archive_sha256"],
    }
    provider_ref = started.get("provider_ref")
    if provider_ref is not None:
        binding["provider_ref"] = provider_ref
    return binding


def _record(path: Path, state: RestoreJournalState, event: dict[str, object]) -> None:
    """Write one transition, and only then let the state know it.

    The record is bound to its operation. A v1 journal has no identity to bind to.
    """
    if state.started.get("version") == _RESTORE_JOURNAL_VERSION:
        event = {**event, **_journal_binding(state.started)}
    _append_restore_journal(path, event)
    state._learn(event)


def record_cache_pin(path: Path, state: RestoreJournalState, cache_path: Path) -> None:
    """Keep the downloaded archive until this restore no longer needs it."""
    if str(cache_path) in state.cache_paths:
        return
    _record(path, state, {"event": "cache_pinned", "cache_path": str(cache_path)})


def record_intent(path: Path, state: RestoreJournalState, blob: StagedBlob) -> None:
    """Announce a file before the restore creates it or adopts the one there."""
    _record(
        path,
        state,
        {
            "event": "intent",
            "key": blob.key,
            "size": blob.size,
            "sha256": blob.sha256,
            "namespace": blob.namespace,
            "generation": state.next_generation_of(blob.key),
        },
    )


def record_publication(
    path: Path, state: RestoreJournalState, item: AppliedBlob
) -> None:
    """Keep the proof of a file that is now in place."""
    receipt = item.receipt
    _record(
        path,
        state,
        {
            "event": "published",
            "key": item.key,
            "generation": item.generation,
            "size": receipt.size,
            "sha256": item.sha256,
            "token": receipt.token,
            "backend": receipt.backend,
            "namespace": receipt.namespace,
            "etag": receipt.etag,
            "version_id": receipt.version_id,
            "device": receipt.device,
            "inode": receipt.inode,
            "ctime_ns": receipt.ctime_ns,
        },
    )


def record_retraction(
    path: Path, state: RestoreJournalState, key: str, generation: int
) -> None:
    """Withdraw a file that is no longer there, so its key can be announced again."""
    _record(path, state, {"event": "retracted", "key": key, "generation": generation})


def record_swap_intent(path: Path, state: RestoreJournalState) -> None:
    """Announce the database swap once. A retry reuses the intent it finds.

    A second one would make the journal invalid and erase the ordering proof
    around the point of no return.
    """
    if not state.database_swap_intent:
        _record(path, state, {"event": "database_swap_intent"})


def record_database_active(path: Path, state: RestoreJournalState) -> None:
    """Acknowledge the database swap, unless the journal already does."""
    if not state.database_active:
        _record(path, state, {"event": "database_active"})


def finish_restore_journal(path: Path, state: RestoreJournalState) -> None:
    """Close the journal of a restore that did everything, then remove it."""
    _record(path, state, {"event": "complete"})
    remove_restore_journal(path)
