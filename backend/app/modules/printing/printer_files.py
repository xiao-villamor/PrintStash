"""Sync and correlate remote printer G-code inventory."""

from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timezone
from hashlib import sha256
from itertools import batched
from pathlib import PurePosixPath
from typing import TYPE_CHECKING

from printstash_core.printers import ProviderError
from printstash_core.printers.bambu_controls import ControlRefusal
from sqlalchemy import Select, func, update
from sqlalchemy import select as sa_select
from sqlmodel import Session, col, select

from app.core.errors import ErrorKind, OperationError
from app.core.time import utcnow
from app.db.affected import affected
from app.db.integer_range import MAX_INTEGER
from app.db.models import (
    File,
    FileType,
    Printer,
    PrinterFile,
    PrinterProvider,
    PrinterRole,
    PrintJob,
    User,
)
from app.db.scopes import live
from app.db.session import get_session_factory
from app.db.stored_ids import stored_id
from app.db.transactions import begin_write, rollback_on_failure
from app.modules.administration.audit import insert_audited_rows
from app.modules.identity import printer_rbac
from app.modules.printing.printer_provider import PrusaLinkProvider
from app.modules.printing.revision_names import (
    VaultMarker,
    basename,
    marked_revisions,
    sliced_archive_name,
)
from app.modules.work import fences

if TYPE_CHECKING:
    from printstash_core.printers import PrinterConfig

    from app.modules.printing.printer_provider import (
        PrinterProviderClient,
        PrinterProviderRegistry,
    )


def _reported_value(raw: Mapping[str, object], *fields: str) -> object:
    for name in fields:
        if (value := raw.get(name)) is not None:
            return value
    return None


def _remote_name(raw: Mapping[str, object]) -> str | None:
    value = _reported_value(raw, "path", "filename", "name")
    if not isinstance(value, str) or not value:
        return None
    return value.lstrip("/")


def _remote_size(raw: Mapping[str, object]) -> int | None:
    value = _reported_value(raw, "size", "size_bytes")
    if isinstance(value, bool) or not isinstance(value, (str, int, float)):
        return None
    if isinstance(value, float) and not value.is_integer():
        return None
    try:
        return int(value)
    except ValueError:
        return None


def _remote_modified(raw: Mapping[str, object]) -> datetime | None:
    value = _reported_value(raw, "modified", "modified_at")
    if isinstance(value, bool) or not isinstance(value, (str, int, float)):
        return None
    try:
        # Moonraker reports a UTC Unix timestamp. Pin the tz so we don't get a
        # server-local naive time (off by the host's UTC offset), matching the
        # aware-UTC convention used everywhere else.
        return datetime.fromtimestamp(float(value), tz=timezone.utc)
    except ValueError, OSError, OverflowError:
        return None


@dataclass(frozen=True, slots=True)
class _ReportedFile:
    name: str
    path: str
    size: int | None
    digest: str | None
    modified: datetime | None


def _read_inventory(
    remote_files: object, *, max_size: int, mounted: bool
) -> dict[str, _ReportedFile]:
    """Validate the complete listing before absence can retire a stored file."""
    invalid = "provider_invalid_response"
    if not isinstance(remote_files, Sequence) or isinstance(remote_files, (str, bytes)):
        raise ProviderError(invalid, code=invalid)
    inventory: dict[str, _ReportedFile] = {}
    for raw in remote_files:
        if not isinstance(raw, Mapping):
            raise ProviderError(invalid, code=invalid)
        name = _remote_name(raw)
        digest = _reported_value(raw, "sha256", "hash")
        size = _remote_size(raw)
        modified = _remote_modified(raw)
        if (
            not name
            or not name.strip()
            or len(name) > 4096
            or "\0" in name
            or (size is None and _reported_value(raw, "size", "size_bytes") is not None)
            or (
                modified is None
                and _reported_value(raw, "modified", "modified_at") is not None
            )
            or (size is not None and not 0 <= size <= max_size)
            or (
                digest is not None
                and (not isinstance(digest, str) or len(digest) > 64 or "\0" in digest)
            )
        ):
            raise ProviderError(invalid, code=invalid)
        path = name
        if mounted:
            root = raw.get("storage_root")
            if (
                not isinstance(root, str)
                or not root
                or "/" in root
                or root in {".", ".."}
            ):
                raise ProviderError(invalid, code=invalid)
            path = f"/{root}/{name}"
            if len(path) > 4096 or "\0" in path:
                raise ProviderError(invalid, code=invalid)
        report = _ReportedFile(name, path, size, digest, modified)
        if inventory.setdefault(name, report) != report:
            raise ProviderError(invalid, code=invalid)
    return inventory


def build_traceable_remote_filename(
    file: File, *, plate_index: int | None = None, native_project: bool = False
) -> str:
    """Return the delivery filename with its Vault revision and selected plate."""
    filename = PurePosixPath(file.original_filename)
    recognized_suffixes = {".gcode", ".bgcode", ".g", ".gco"}
    extension_only_suffix = "." + filename.name.lstrip(".")
    if (
        filename.name.startswith(".")
        and extension_only_suffix.lower() in recognized_suffixes
    ):
        # A recognized extension with no named stem uses the display fallback,
        # independently of pathlib's treatment of leading dots.
        suffix = extension_only_suffix
        stem = "print"
    else:
        suffix = filename.suffix
        if suffix.lower() not in recognized_suffixes:
            suffix = ".gcode"
        stem = filename.stem or "print"
    if native_project:
        suffix = ".3mf"
    safe_stem = re.sub(r"[^A-Za-z0-9._-]+", "-", stem).strip(".-_") or "print"
    plate_suffix = f"-plate-{plate_index}" if plate_index is not None else ""
    marker = f"vault-f{file.id}-{file.sha256[:12]}"
    max_stem_len = max(1, 512 - len(marker) - len(suffix) - len(plate_suffix) - 2)
    return f"{safe_stem[:max_stem_len]}{plate_suffix}__{marker}{suffix}"


def _latest_per_key(session: Session, ranked: Select) -> dict:
    candidates = ranked.subquery()
    return dict(
        session.exec(
            select(candidates.c.key, candidates.c.file_id).where(
                candidates.c.position == 1
            )
        ).all()
    )


def confirmed_revision_id(session: Session, remote: PrinterFile) -> int | None:
    if remote.matched_by in {"upload_history", "vault_marker"}:
        if remote.file_id is None:
            raise OperationError("file_not_found", kind=ErrorKind.NOT_FOUND)
        return remote.file_id
    if remote.matched_by != "vault_marker_mismatch":
        return None

    marker = VaultMarker.read(remote.remote_filename)
    if marker is None or marker.file_id is None:
        return None
    revision = session.get(File, marker.file_id)
    if (
        revision is None
        or revision.file_type != FileType.GCODE
        or not marker.names(revision.sha256)
    ):
        return None
    return marker.file_id


def _filename_matches(
    session: Session, remote_names: set[str]
) -> dict[str, tuple[int, str]]:
    """Match by stored filename: as written, then in any case, then its archive.

    A repeated filename means its newest revision. An archive counts only when a
    single revision has that name. SQLite's lower() folds ASCII only, so names are
    folded again here.
    """
    wanted = {basename(name) for name in remote_names}
    wanted.update(
        archive for name in remote_names if (archive := sliced_archive_name(name))
    )
    if not wanted:
        return {}
    stored, folded = col(File.original_filename), func.lower(File.original_filename)
    newest = (col(File.uploaded_at).desc(), col(File.id))
    candidates = (
        sa_select(
            stored.label("name"),
            folded.label("folded"),
            col(File.id).label("file_id"),
            func.row_number().over(partition_by=stored, order_by=newest).label("same"),
            func.row_number()
            .over(partition_by=folded, order_by=newest)
            .label("position"),
            func.count().over(partition_by=folded).label("revisions"),
        )
        .where(
            col(File.file_type) == FileType.GCODE,
            live(File),
            stored.in_(wanted) | folded.in_({name.lower() for name in wanted}),
        )
        .subquery()
    )
    exact: dict[str, int] = {}
    any_case: dict[str, tuple[int, int]] = {}
    for row in session.execute(
        sa_select(candidates).where(
            (candidates.c.same == 1) | (candidates.c.position == 1)
        )
    ).all():
        if row.same == 1:
            exact[row.name] = row.file_id
        if row.position == 1:
            folded_name = row.folded.lower()
            file_id, revisions = any_case.get(folded_name, (row.file_id, 0))
            any_case[folded_name] = (file_id, revisions + row.revisions)

    matches: dict[str, tuple[int, str]] = {}
    for remote_name in remote_names:
        name = basename(remote_name)
        archive = sliced_archive_name(remote_name)
        if name in exact:
            matches[remote_name] = (exact[name], "filename")
        elif name.lower() in any_case:
            matches[remote_name] = (any_case[name.lower()][0], "filename")
        elif archive is not None and archive.lower() in any_case:
            file_id, revisions = any_case[archive.lower()]
            if revisions == 1:
                matches[remote_name] = (file_id, "sliced_archive")
    return matches


def _inventory_matches(
    session: Session, printer_id: int, reports: list[tuple[str, int | None]]
) -> dict[tuple[str, int | None], tuple[int | None, str]]:
    """Apply the matching ladder in order, querying only keys still unresolved."""
    matches: dict[tuple[str, int | None], tuple[int | None, str]] = {}
    marked = marked_revisions(session, {key[0] for key in reports})
    for key in reports:
        if key[0] in marked:
            revision = marked[key[0]]
            matches[key] = (
                (revision.file_id, "vault_marker")
                if revision is not None
                else (None, "vault_marker_mismatch")
            )

    remaining = set(reports).difference(matches)
    if remaining:
        name = col(PrintJob.remote_filename)
        history = _latest_per_key(
            session,
            select(
                name.label("key"),
                col(PrintJob.file_id).label("file_id"),
                func.row_number()
                .over(
                    partition_by=name,
                    order_by=(col(PrintJob.created_at).desc(), col(PrintJob.id)),
                )
                .label("position"),
            ).where(
                PrintJob.printer_id == printer_id,
                PrintJob.source == "vault",
                name.in_({key[0] for key in remaining}),
            ),
        )
        matches.update(
            {
                key: (history[key[0]], "upload_history")
                for key in remaining
                if key[0] in history
            }
        )

    unnamed = {key[0] for key in set(reports).difference(matches)}
    named = _filename_matches(session, unnamed)
    matches.update({key: named[key[0]] for key in reports if key[0] in named})

    sizes = {
        key: key[1] for key in set(reports).difference(matches) if key[1] is not None
    }
    if sizes:
        size = col(File.size_bytes)
        found = _latest_per_key(
            session,
            select(
                size.label("key"),
                col(File.id).label("file_id"),
                func.row_number()
                .over(
                    partition_by=size,
                    order_by=(col(File.uploaded_at).desc(), col(File.id)),
                )
                .label("position"),
            ).where(
                File.file_type == FileType.GCODE,
                live(File),
                size.in_(set(sizes.values())),
            ),
        )
        matches.update(
            {
                key: (found[value], "size")
                for key, value in sizes.items()
                if value in found
            }
        )
    return matches


def _lock_inventory(session: Session, printer_id: int) -> Printer:
    begin_write(session, immediate=True)
    printer = session.exec(
        select(Printer)
        .where(Printer.id == printer_id, live(Printer))
        .with_for_update()
        .execution_options(populate_existing=True)
    ).one_or_none()
    if printer is None:
        raise OperationError("printer_not_found", kind=ErrorKind.NOT_FOUND)
    return printer


def _inventory_key(printer_id: int) -> str:
    return f"printer-files:{printer_id}"


def retire_inventory(session: Session, printer_id: int) -> None:
    """Keep prior observations out of the new connection's file list."""
    fences.invalidate_read(session, _inventory_key(printer_id))
    now = utcnow()
    affected(
        session,
        update(PrinterFile)
        .where(
            col(PrinterFile.printer_id) == printer_id,
            col(PrinterFile.missing_since).is_(None),
        )
        .values(missing_since=now, updated_at=now),
    )


@dataclass(frozen=True)
class _InventoryAccess:
    user_id: int
    auth_version: int
    printer_epoch: str
    registry: PrinterProviderRegistry
    config: PrinterConfig = field(repr=False)

    def recheck(self, session: Session, printer: Printer) -> None:
        actor = session.get(User, self.user_id, populate_existing=True)
        if not actor or not actor.is_active or actor.auth_version != self.auth_version:
            raise OperationError("printer_permission_denied", kind=ErrorKind.FORBIDDEN)
        printer_rbac.require_printer_role(
            session, actor, stored_id(printer), PrinterRole.ADMIN
        )
        if (
            printer.edit_epoch != self.printer_epoch
            or printer.provider.value != self.config.provider_id.value
            or self.registry.config_for_printer(printer) != self.config
        ):
            raise OperationError("edit_conflict", kind=ErrorKind.CONFLICT)


@dataclass(frozen=True)
class _InventoryRead:
    access: _InventoryAccess
    ticket: fences.ReadTicket
    removes_file: bool = False

    def claim(self, session: Session, printer: Printer) -> bool:
        self.access.recheck(session, printer)
        current = fences.consume_read(session, self.ticket)
        if not current and self.ticket.expired:
            if self.removes_file:
                raise OperationError("edit_conflict", kind=ErrorKind.CONFLICT)
            raise OperationError("printer_file_list_timeout", kind=ErrorKind.TIMEOUT)
        return current


def _removal_key(row_id: int) -> str:
    return f"printer-file-delete:{row_id}"


def deletion_etag(row: PrinterFile, printer: Printer) -> str:
    """Bind the confirmation to the observed file even if SQLite reuses its ID."""
    identity = (
        row.printer_id,
        printer.edit_epoch,
        printer.edit_version,
        printer.provider.value,
        stored_id(row),
        row.remote_filename,
        row.created_at.isoformat(),
        row.updated_at.isoformat(),
        row.size_bytes,
        row.sha256,
        row.modified_at.isoformat() if row.modified_at else None,
    )
    return f'"{sha256(json.dumps(identity).encode()).hexdigest()}"'


def require_deletion_tag(
    row: PrinterFile, printer: Printer, if_match: str | None
) -> None:
    if if_match is None:
        raise OperationError(
            "edit_precondition_required", kind=ErrorKind.PRECONDITION_REQUIRED
        )
    if if_match != deletion_etag(row, printer):
        raise OperationError("edit_conflict", kind=ErrorKind.PRECONDITION_FAILED)


@dataclass(frozen=True)
class _Removal:
    row_id: int
    name: str
    created_at: datetime
    updated_at: datetime
    size: int | None
    digest: str | None
    modified_at: datetime | None

    @classmethod
    def capture(cls, row: PrinterFile) -> _Removal:
        return cls(
            stored_id(row),
            row.remote_filename,
            row.created_at,
            row.updated_at,
            row.size_bytes,
            row.sha256,
            row.modified_at,
        )

    def current(self, session: Session, printer_id: int) -> PrinterFile | None:
        row = session.get(PrinterFile, self.row_id, populate_existing=True)
        if (
            row is None
            or row.printer_id != printer_id
            or row.remote_filename != self.name
            or row.created_at != self.created_at
            or row.size_bytes != self.size
            or row.sha256 != self.digest
            or row.modified_at != self.modified_at
        ):
            return None
        return row

    def before_send(self, session: Session, printer_id: int) -> None:
        row = self.current(session, printer_id)
        if (
            row is None
            or row.missing_since is not None
            or row.updated_at != self.updated_at
        ):
            raise OperationError("edit_conflict", kind=ErrorKind.CONFLICT)

    def after_discovery(
        self, session: Session, printer_id: int, read: _InventoryRead
    ) -> None:
        """Check the ticket and the file after the storage lookup, just before DELETE."""
        with rollback_on_failure(session):
            printer = _lock_inventory(session, printer_id)
            read.access.recheck(session, printer)
            self.before_send(session, printer_id)
            if not fences.read_is_current(session, read.ticket):
                raise OperationError("edit_conflict", kind=ErrorKind.CONFLICT)
            session.commit()


async def refresh_printer_files(
    session: Session,
    *,
    printer: Printer,
    actor: User,
    provider: PrinterProviderClient,
    registry: PrinterProviderRegistry,
    remove: PrinterFile | None = None,
) -> list[PrinterFile]:
    """Order remote observations without holding a database lock during I/O.

    A confirmed deletion must survive even if the following listing fails.
    Record it and retire earlier observations in the same short transaction.
    """
    printer_id = stored_id(printer)
    key = _inventory_key(printer_id)
    access = _InventoryAccess(
        stored_id(actor),
        actor.auth_version,
        printer.edit_epoch,
        registry,
        registry.config_for_printer(printer),
    )
    target = _Removal.capture(remove) if remove else None
    with rollback_on_failure(session):
        access.recheck(session, _lock_inventory(session, printer_id))
        if target:
            target.before_send(session, printer_id)
            if (
                printer.provider == PrinterProvider.PRUSALINK
                and not target.name.startswith("/")
            ):
                raise OperationError(
                    "provider_storage_changed", kind=ErrorKind.CONFLICT
                )
        read = _InventoryRead(
            access,
            fences.begin_read(session, _removal_key(target.row_id) if target else key),
            removes_file=target is not None,
        )
        session.commit()

    deleted = False
    try:
        try:
            if target:
                if isinstance(provider, PrusaLinkProvider):
                    await provider.delete_file(
                        target.name,
                        before_delete=lambda: target.after_discovery(
                            session, printer_id, read
                        ),
                    )
                else:
                    await provider.delete_file(target.name)
                if not read.claim(session, _lock_inventory(session, printer_id)):
                    session.commit()
                    return list_printer_files(session, printer_id=printer_id)
                if current_row := target.current(session, printer_id):
                    session.delete(current_row)
                next_read = _InventoryRead(access, fences.begin_read(session, key))
                session.commit()
                read = next_read
                deleted = True
            remote_files = await provider.list_files()
            return sync_printer_files(
                session, printer_id=printer_id, remote_files=remote_files, ticket=read
            )
        except ProviderError as exc:
            destination = _lock_inventory(session, printer_id)
            current = read.claim(session, destination)
            if not deleted and current and exc.code not in ControlRefusal:
                destination.last_error = exc.detail
                destination.updated_at = utcnow()
            session.commit()
            if deleted:
                return list_printer_files(session, printer_id=printer_id)
            failure = exc
    except BaseException:
        session.rollback()
        fences.consume_read(session, read.ticket)
        session.commit()
        raise
    if failure.code == "provider_storage_changed":
        raise OperationError(failure.code, kind=ErrorKind.CONFLICT) from failure
    raise failure


def _update_inventory_row(
    row: PrinterFile,
    file_id: int | None,
    matched_by: str,
    size_bytes: int | None,
    sha256: str | None,
    modified_at: datetime | None,
    *,
    refresh: bool,
    plate_index: int | None = None,
) -> None:
    if refresh:
        # Keep a known plate only while the same Artifact is still on the printer.
        if (
            row.file_id != file_id
            or row.missing_since is not None
            or (
                size_bytes is not None
                and row.size_bytes is not None
                and size_bytes != row.size_bytes
            )
            or (sha256 and row.sha256 and sha256 != row.sha256)
        ):
            row.plate_index = None
    else:
        row.plate_index = plate_index
    row.file_id = file_id
    row.size_bytes = size_bytes
    row.sha256 = sha256
    row.matched_by = matched_by
    row.modified_at = modified_at
    row.last_seen_at = row.updated_at = utcnow()
    row.missing_since = None


def find_printer_file(
    session: Session, printer: Printer, name: str, *, include_missing: bool = False
) -> PrinterFile | None:
    """Look up the printer-relative name, including a PrusaLink mount if known."""
    remote = col(PrinterFile.remote_filename)
    matches = remote == name
    if printer.provider == PrinterProvider.PRUSALINK:
        matches = matches | (
            remote.startswith("/") & remote.endswith("/" + name, autoescape=True)
        )
    query = select(PrinterFile).where(PrinterFile.printer_id == printer.id, matches)
    if not include_missing:
        query = query.where(col(PrinterFile.missing_since).is_(None))
    return next(
        (row for row in session.exec(query) if row.name_on_storage == name), None
    )


def record_upload(
    printer_id: int,
    file_id: int,
    remote_filename: str,
    plate_index: int | None,
    size_bytes: int,
    sha256: str,
    storage_root: str | None,
) -> None:
    """An acknowledged upload remains on the printer even if the start is refused."""
    with get_session_factory().scoped_session() as session:
        upsert_printer_file(
            session,
            printer_id=printer_id,
            file_id=file_id,
            remote_filename=remote_filename,
            size_bytes=size_bytes,
            sha256=sha256,
            matched_by="upload_history",
            plate_index=plate_index,
            storage_root=storage_root,
        )


def upsert_printer_file(
    session: Session,
    *,
    printer_id: int,
    remote_filename: str,
    file_id: int | None = None,
    size_bytes: int | None = None,
    sha256: str | None = None,
    matched_by: str | None = None,
    modified_at: datetime | None = None,
    plate_index: int | None = None,
    storage_root: str | None = None,
) -> PrinterFile:
    printer = _lock_inventory(session, printer_id)
    fences.invalidate_read(session, _inventory_key(printer_id))
    row = find_printer_file(session, printer, remote_filename, include_missing=True)
    path = f"/{storage_root}/{remote_filename}" if storage_root else remote_filename
    if row is None:
        row = PrinterFile(printer_id=printer_id, remote_filename=path)
    else:
        fences.invalidate_read(session, _removal_key(stored_id(row)))
        row.remote_filename = path

    refresh = file_id is None and matched_by is None
    if refresh:
        key = (remote_filename, size_bytes)
        file_id, matched_by = _inventory_matches(session, printer_id, [key]).get(
            key, (None, "external")
        )
    _update_inventory_row(
        row,
        file_id,
        matched_by or ("upload_history" if file_id else "external"),
        size_bytes,
        sha256,
        modified_at,
        refresh=refresh,
        plate_index=plate_index,
    )
    session.add(row)
    session.commit()
    session.refresh(row)
    return row


def sync_printer_files(
    session: Session,
    *,
    printer_id: int,
    remote_files: Sequence[Mapping[str, object]],
    ticket: _InventoryRead | None = None,
) -> list[PrinterFile]:
    max_size = (
        2**31 - 1 if session.get_bind().dialect.name == "postgresql" else MAX_INTEGER
    )
    inventory = _read_inventory(
        remote_files,
        max_size=max_size,
        mounted=ticket is not None
        and ticket.access.config.provider_id.value == PrinterProvider.PRUSALINK.value,
    )
    printer = _lock_inventory(session, printer_id)
    if ticket is None:
        fences.invalidate_read(session, _inventory_key(printer_id))
    elif not ticket.claim(session, printer):
        session.commit()
        return list_printer_files(session, printer_id=printer_id)
    existing = session.exec(
        select(PrinterFile).where(PrinterFile.printer_id == printer_id)
    ).all()
    by_name: dict[str, PrinterFile] = {}
    for row in existing:
        by_name.setdefault(row.name_on_storage, row)
    added: list[PrinterFile] = []
    for batch in batched(inventory.values(), 256, strict=False):
        matches = _inventory_matches(
            session, printer_id, [(file.name, file.size) for file in batch]
        )
        for file in batch:
            name, size = file.name, file.size
            row = by_name.get(name)
            if row is None:
                row = PrinterFile(printer_id=printer_id, remote_filename=file.path)
                added.append(row)
            else:
                row.remote_filename = file.path
            file_id, matched_by = matches.get((name, size), (None, "external"))
            _update_inventory_row(
                row,
                file_id,
                matched_by,
                size,
                file.digest,
                file.modified,
                refresh=True,
            )

    insert_audited_rows(session, added, PrinterFile.remote_filename)
    now = utcnow()
    for row in existing:
        if row.name_on_storage in inventory:
            continue
        if row.file_id is not None:
            # Vault-linked revisions are kept and flagged so the disappearance
            # of a known print stays visible in history.
            if row.missing_since is None:
                row.missing_since = now
                row.updated_at = now
                session.add(row)
        else:
            # External/unmatched files that vanish carry no history worth
            # keeping, so drop them outright.
            session.delete(row)
    session.commit()
    return list(
        session.exec(
            select(PrinterFile)
            .where(PrinterFile.printer_id == printer_id)
            .order_by(col(PrinterFile.remote_filename).asc())
        ).all()
    )


def list_printer_files(session: Session, *, printer_id: int) -> list[PrinterFile]:
    return list(
        session.exec(
            select(PrinterFile)
            .where(
                PrinterFile.printer_id == printer_id,
                col(PrinterFile.missing_since).is_(None),
            )
            .order_by(col(PrinterFile.remote_filename).asc())
        ).all()
    )
